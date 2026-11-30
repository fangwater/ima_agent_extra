//! Full PP-OCRv4 (Det + Cls + Rec) pipeline, CTC decoder, ultra-tall strip tiling,
//! and seam line deduplication matching `rapidocr_onnxruntime-1.4.4` + `agent/ocr_worker.py`.

use std::io::Cursor;
use std::path::Path;

use image::{ImageReader, Limits};
use ndarray::Array4;
use ort::session::{RunOptions, Session};
use ort::value::TensorRef;
use serde::{Deserialize, Serialize};

use crate::geometry::{
    box_score_fast, dilate_2x2, extract_component_hulls, min_area_rect, order_quad_points,
    pad_border_3ch, resize_bilinear_3ch, rotate180_3ch, unclip_quad, warp_perspective_crop, Pt,
    Quad,
};
use crate::grid_ocr::{
    detect_tables_crop, detect_tables_gray, rgb_to_gray, GridTable, HorizontalTable,
};

/// Default RapidOCR + `ocr_worker.py` pipeline parameters.
#[derive(Debug, Clone)]
pub struct PipelineParams {
    pub max_side_len: usize,
    pub min_side_len: usize,
    pub min_height: usize,
    pub width_height_ratio: f64,
    pub det_limit_side_len: usize,
    pub det_thresh: f32,
    pub det_box_thresh: f32,
    pub det_max_candidates: usize,
    pub det_unclip_ratio: f32,
    pub det_use_dilation: bool,
    pub cls_batch_num: usize,
    pub cls_thresh: f32,
    pub rec_batch_num: usize,
    pub text_score: f64,
    pub max_pixels: u64,
}

impl Default for PipelineParams {
    fn default() -> Self {
        Self {
            max_side_len: 3200,
            min_side_len: 30,
            min_height: 30,
            width_height_ratio: 8.0,
            det_limit_side_len: 736,
            det_thresh: 0.3,
            det_box_thresh: 0.5,
            det_max_candidates: 2000,
            det_unclip_ratio: 1.6,
            det_use_dilation: true,
            cls_batch_num: 6,
            cls_thresh: 0.9,
            rec_batch_num: 6,
            text_score: 0.5,
            max_pixels: 178_956_970,
        }
    }
}

/// One OCR line serialized as `[[[x,y], [x,y], [x,y], [x,y]], text, confidence]`
/// matching `agent/ocr_worker.py`'s exact JSON wire format.
#[derive(Debug, Clone, PartialEq)]
pub struct OcrLine {
    pub points: [[f64; 2]; 4],
    pub text: String,
    pub confidence: f64,
}

impl Serialize for OcrLine {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        use serde::ser::SerializeTuple;
        let mut tup = serializer.serialize_tuple(3)?;
        tup.serialize_element(&self.points)?;
        tup.serialize_element(&self.text)?;
        tup.serialize_element(&self.confidence)?;
        tup.end()
    }
}

impl<'de> Deserialize<'de> for OcrLine {
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let (points, text, confidence): ([[f64; 2]; 4], String, f64) =
            Deserialize::deserialize(deserializer)?;
        Ok(Self {
            points,
            text,
            confidence,
        })
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RecognizeResponse {
    pub lines: Vec<OcrLine>,
    pub grids: Vec<GridTable>,
    pub h_tables: Vec<HorizontalTable>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub width: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub height: Option<usize>,
}

/// Cls + Rec sessions owned by a single OCR worker slot.
pub struct RecWorkerSessions {
    pub cls: Session,
    pub rec: Session,
    pub cuda_device: Option<i32>,
}

/// Callback-based Det session checkout so a bounded Det pool can feed many concurrent Cls+Rec workers.
pub trait DetRunner {
    fn run_det_with<F, R>(&self, f: F) -> Result<R, String>
    where
        F: FnOnce(&mut Session, Option<i32>) -> Result<R, String>;
}

/// Build the ORT `memory.enable_memory_arena_shrinkage` device list.
/// Shrinks both CPU and the session's bound CUDA GPU arena so variable-size PDF pages
/// do not cause monotonic VRAM creep across long-running jobs.
pub fn arena_shrinkage_list(cuda_device: Option<i32>) -> String {
    match cuda_device {
        Some(dev_id) => format!("cpu:0;gpu:{dev_id}"),
        None => "cpu:0".to_string(),
    }
}

/// Build the CTC character vocabulary from the `ch_PP-OCRv4_rec_infer.onnx` `character` metadata.
///
/// Exact match to `rapidocr_onnxruntime.ch_ppocr_rec.utils.CTCLabelDecode`:
/// index 0 = "blank", indices 1..=N = metadata lines, index N+1 = " ".
pub fn build_character_dict(raw_metadata: &str) -> Vec<String> {
    let mut chars: Vec<String> = Vec::with_capacity(6626);
    chars.push("blank".to_string());
    for line in raw_metadata.lines() {
        chars.push(line.to_string());
    }
    chars.push(" ".to_string());
    chars
}

/// CTC greedy decode for a single sequence slice of shape `[seq_len, vocab_size]`.
pub fn ctc_greedy_decode(
    logits: &[f32],
    seq_len: usize,
    vocab_size: usize,
    vocab: &[String],
) -> (String, f64) {
    let mut text = String::new();
    let mut conf_sum = 0.0f64;
    let mut conf_cnt = 0usize;
    let mut prev_idx: Option<usize> = None;

    for t in 0..seq_len {
        let row = &logits[t * vocab_size..(t + 1) * vocab_size];
        let mut best_idx = 0usize;
        let mut best_val = f32::NEG_INFINITY;
        for (i, &v) in row.iter().enumerate() {
            if v > best_val {
                best_val = v;
                best_idx = i;
            }
        }
        let is_dup = prev_idx == Some(best_idx);
        prev_idx = Some(best_idx);
        if best_idx == 0 || is_dup {
            continue;
        }
        if let Some(ch) = vocab.get(best_idx) {
            text.push_str(ch);
            conf_sum += best_val as f64;
            conf_cnt += 1;
        }
    }

    let conf = if conf_cnt == 0 {
        0.0
    } else {
        conf_sum / conf_cnt as f64
    };
    (text, conf)
}

/// Decode an image file with decompression-bomb pixel check before full pixel allocation.
pub fn load_rgb_from_path(path: &Path, max_pixels: u64) -> Result<(Vec<u8>, usize, usize), String> {
    let dim_reader = ImageReader::open(path)
        .map_err(|e| format!("failed to open image {}: {e}", path.display()))?
        .with_guessed_format()
        .map_err(|e| format!("failed to detect format for {}: {e}", path.display()))?;
    check_dimensions(dim_reader, max_pixels)?;

    let mut reader = ImageReader::open(path)
        .map_err(|e| format!("failed to open image {}: {e}", path.display()))?
        .with_guessed_format()
        .map_err(|e| format!("failed to detect format for {}: {e}", path.display()))?;
    apply_limits(&mut reader, max_pixels);
    let dyn_img = reader
        .decode()
        .map_err(|e| format!("failed to decode image {}: {e}", path.display()))?;
    let rgb = dyn_img.to_rgb8();
    let (w, h) = (rgb.width() as usize, rgb.height() as usize);
    Ok((rgb.into_raw(), w, h))
}

/// Decode raw image bytes with decompression-bomb pixel check before full pixel allocation.
pub fn load_rgb_from_bytes(
    bytes: &[u8],
    max_pixels: u64,
) -> Result<(Vec<u8>, usize, usize), String> {
    if bytes.is_empty() {
        return Err("image payload is empty".to_string());
    }
    let dim_reader = ImageReader::new(Cursor::new(bytes))
        .with_guessed_format()
        .map_err(|e| format!("failed to detect image format from bytes: {e}"))?;
    check_dimensions(dim_reader, max_pixels)?;

    let mut reader = ImageReader::new(Cursor::new(bytes))
        .with_guessed_format()
        .map_err(|e| format!("failed to detect image format from bytes: {e}"))?;
    apply_limits(&mut reader, max_pixels);
    let dyn_img = reader
        .decode()
        .map_err(|e| format!("failed to decode image bytes: {e}"))?;
    let rgb = dyn_img.to_rgb8();
    let (w, h) = (rgb.width() as usize, rgb.height() as usize);
    Ok((rgb.into_raw(), w, h))
}

fn apply_limits<R: std::io::BufRead + std::io::Seek>(reader: &mut ImageReader<R>, max_pixels: u64) {
    let mut limits = Limits::default();
    limits.max_image_width = Some(65536);
    limits.max_image_height = Some(131072);
    limits.max_alloc = Some(
        max_pixels
            .saturating_mul(6)
            .max(64 * 1024 * 1024),
    );
    reader.limits(limits);
}

fn check_dimensions<R: std::io::BufRead + std::io::Seek>(
    mut reader: ImageReader<R>,
    max_pixels: u64,
) -> Result<(usize, usize), String> {
    apply_limits(&mut reader, max_pixels);
    if reader.format().is_none() {
        return Err("unsupported or unrecognized image format".to_string());
    }
    let (w, h) = reader
        .into_dimensions()
        .map_err(|e| format!("failed to read image dimensions: {e}"))?;
    if w == 0 || h == 0 {
        return Err("image has zero width or height".to_string());
    }
    let pixels = (w as u64).saturating_mul(h as u64);
    if pixels > max_pixels {
        return Err(format!(
            "DecompressionBombError: image size ({pixels} pixels, {w}x{h}) exceeds limit of {max_pixels} pixels"
        ));
    }
    Ok((w as usize, h as usize))
}

/// Convert RGB buffer to BGR buffer (matching PaddleOCR / `rapidocr_onnxruntime` `LoadImage(path)`).
fn rgb_to_bgr(rgb: &[u8]) -> Vec<u8> {
    let mut bgr = vec![0u8; rgb.len()];
    for (dst, src) in bgr.as_chunks_mut::<3>().0.iter_mut().zip(rgb.as_chunks::<3>().0) {
        dst[0] = src[2];
        dst[1] = src[1];
        dst[2] = src[0];
    }
    bgr
}

/// Extract a rectangular sub-region `[top..bottom, left..right]` from a 3-channel RGB image.
fn crop_rgb(
    rgb: &[u8],
    full_w: usize,
    left: usize,
    top: usize,
    right: usize,
    bottom: usize,
) -> (Vec<u8>, usize, usize) {
    let cw = right - left;
    let ch = bottom - top;
    let mut out = vec![0u8; cw * ch * 3];
    for y in 0..ch {
        let s_off = ((top + y) * full_w + left) * 3;
        let d_off = y * cw * 3;
        out[d_off..d_off + cw * 3].copy_from_slice(&rgb[s_off..s_off + cw * 3]);
    }
    (out, cw, ch)
}

fn round_to_mult_32(val: f64) -> usize {
    let truncated = val as usize;
    let rounded = ((truncated as f64) / 32.0).round() as usize * 32;
    rounded.max(32)
}

/// Sort detected boxes top-to-bottom, left-to-right matching `RapidOCR::sorted_boxes`.
pub fn sorted_boxes(mut boxes: Vec<Quad>) -> Vec<Quad> {
    boxes.sort_by(|a, b| {
        a[0][1]
            .total_cmp(&b[0][1])
            .then_with(|| a[0][0].total_cmp(&b[0][0]))
    });
    let n = boxes.len();
    if n <= 1 {
        return boxes;
    }
    for i in 0..(n - 1) {
        let mut j = i as isize;
        while j >= 0 {
            let ju = j as usize;
            if (boxes[ju + 1][0][1] - boxes[ju][0][1]).abs() < 10.0
                && boxes[ju + 1][0][0] < boxes[ju][0][0]
            {
                boxes.swap(ju, ju + 1);
                j -= 1;
            } else {
                break;
            }
        }
    }
    boxes
}

fn poly_bounds(points: &[[f64; 2]; 4]) -> (f64, f64, f64, f64) {
    let mut x0 = f64::INFINITY;
    let mut y0 = f64::INFINITY;
    let mut x1 = f64::NEG_INFINITY;
    let mut y1 = f64::NEG_INFINITY;
    for p in points {
        x0 = x0.min(p[0]);
        y0 = y0.min(p[1]);
        x1 = x1.max(p[0]);
        y1 = y1.max(p[1]);
    }
    (x0, y0, x1, y1)
}

/// Exact port of `agent/ocr_worker.py::_dedup_seam_lines`.
pub fn dedup_seam_lines(items: Vec<OcrLine>) -> Vec<OcrLine> {
    let mut kept: Vec<OcrLine> = Vec::with_capacity(items.len());
    for item in items {
        let (bx0, by0, bx1, by1) = poly_bounds(&item.points);
        let bw = 1.0f64.max(bx1 - bx0);
        let bh = 1.0f64.max(by1 - by0);
        let mut dup_idx = None;
        for (idx, prev) in kept.iter().enumerate() {
            let (px0, py0, px1, py1) = poly_bounds(&prev.points);
            let pw = 1.0f64.max(px1 - px0);
            let ph = 1.0f64.max(py1 - py0);
            let y_ov = by1.min(py1) - by0.max(py0);
            let x_ov = bx1.min(px1) - bx0.max(px0);
            if y_ov >= 0.55 * bh.min(ph) && x_ov >= 0.5 * bw.min(pw) {
                dup_idx = Some(idx);
                break;
            }
        }
        match dup_idx {
            None => kept.push(item),
            Some(idx) => {
                let prev = &kept[idx];
                let item_len = item.text.chars().count();
                let prev_len = prev.text.chars().count();
                if (item_len, item.confidence) > (prev_len, prev.confidence) {
                    kept[idx] = item;
                }
            }
        }
    }
    kept
}

/// Run the full PP-OCRv4 (Det + Cls + Rec) pipeline on a single RGB image buffer.
fn run_ppocr_on_rgb<D: DetRunner>(
    det_runner: &D,
    sessions: &mut RecWorkerSessions,
    vocab: &[String],
    params: &PipelineParams,
    rgb: &[u8],
    raw_w: usize,
    raw_h: usize,
) -> Result<Vec<OcrLine>, String> {
    if raw_w == 0 || raw_h == 0 {
        return Ok(Vec::new());
    }

    // RapidOCR LoadImage converts PIL RGB -> BGR for model inference.
    let mut img = rgb_to_bgr(rgb);
    let mut cur_w = raw_w;
    let mut cur_h = raw_h;

    // 1. RapidOCR preprocess: reduce_max_side + increase_min_side
    let mut ratio_h = 1.0f32;
    let mut ratio_w = 1.0f32;

    let max_val = cur_h.max(cur_w);
    if max_val > params.max_side_len {
        let ratio = params.max_side_len as f64 / max_val as f64;
        let rw = round_to_mult_32(cur_w as f64 * ratio);
        let rh = round_to_mult_32(cur_h as f64 * ratio);
        img = resize_bilinear_3ch(&img, cur_w, cur_h, rw, rh);
        ratio_h = cur_h as f32 / rh as f32;
        ratio_w = cur_w as f32 / rw as f32;
        cur_w = rw;
        cur_h = rh;
    }

    let min_val = cur_h.min(cur_w);
    if min_val < params.min_side_len {
        let ratio = params.min_side_len as f64 / min_val as f64;
        let rw = round_to_mult_32(cur_w as f64 * ratio);
        let rh = round_to_mult_32(cur_h as f64 * ratio);
        img = resize_bilinear_3ch(&img, cur_w, cur_h, rw, rh);
        ratio_h *= cur_h as f32 / rh as f32;
        ratio_w *= cur_w as f32 / rw as f32;
        cur_w = rw;
        cur_h = rh;
    }

    // 2. RapidOCR maybe_add_letterbox
    let use_limit_ratio = (cur_w as f64 / cur_h as f64) > params.width_height_ratio;
    let pad_top = if cur_h <= params.min_height || use_limit_ratio {
        let new_h = ((cur_w as f64 / params.width_height_ratio) as usize).max(params.min_height) * 2;
        let padding_h = new_h.abs_diff(cur_h) / 2;
        if padding_h > 0 {
            let (padded, pw, ph) = pad_border_3ch(&img, cur_w, cur_h, padding_h, padding_h, 0, 0);
            img = padded;
            cur_w = pw;
            cur_h = ph;
        }
        padding_h
    } else {
        0
    };

    // 3. TextDetector (DBNet) — checks out a bounded det session only for the det call
    let dt_boxes =
        det_runner.run_det_with(|det, cuda_dev| run_det(det, cuda_dev, params, &img, cur_w, cur_h))?;
    if dt_boxes.is_empty() {
        return Ok(Vec::new());
    }
    let dt_boxes = sorted_boxes(dt_boxes);

    // 4. Perspective-warp crops
    let mut crops: Vec<(Vec<u8>, usize, usize)> = Vec::with_capacity(dt_boxes.len());
    let mut valid_boxes: Vec<Quad> = Vec::with_capacity(dt_boxes.len());
    for quad in dt_boxes {
        if let Some(crop) = warp_perspective_crop(&img, cur_w, cur_h, &quad) {
            crops.push(crop);
            valid_boxes.push(quad);
        }
    }
    if crops.is_empty() {
        return Ok(Vec::new());
    }

    // 5. TextClassifier (0 vs 180 degrees)
    run_cls(&mut sessions.cls, sessions.cuda_device, params, &mut crops)?;

    // 6. TextRecognizer (PP-OCRv4 Rec + CTC greedy decode)
    let rec_res = run_rec(&mut sessions.rec, sessions.cuda_device, vocab, params, &crops)?;

    // 7. Map coordinates back to original image space & filter by text_score
    let mut lines = Vec::with_capacity(valid_boxes.len());
    for (quad, (text, score)) in valid_boxes.into_iter().zip(rec_res) {
        if score < params.text_score {
            continue;
        }
        let mut pts = [[0.0f64; 2]; 4];
        for (i, p) in quad.iter().enumerate() {
            let ox = ((p[0]) * ratio_w).clamp(0.0, raw_w as f32) as f64;
            let oy = ((p[1] - pad_top as f32) * ratio_h).clamp(0.0, raw_h as f32) as f64;
            pts[i] = [ox, oy];
        }
        lines.push(OcrLine {
            points: pts,
            text,
            confidence: score,
        });
    }

    Ok(lines)
}

fn run_det(
    session: &mut Session,
    cuda_device: Option<i32>,
    params: &PipelineParams,
    img: &[u8],
    ori_w: usize,
    ori_h: usize,
) -> Result<Vec<Quad>, String> {
    // limit_type == "min", limit_side_len == 736
    let min_side = ori_h.min(ori_w);
    let ratio = if min_side < params.det_limit_side_len {
        params.det_limit_side_len as f64 / min_side as f64
    } else {
        1.0
    };
    let det_w = round_to_mult_32(ori_w as f64 * ratio);
    let det_h = round_to_mult_32(ori_h as f64 * ratio);
    let resized = resize_bilinear_3ch(img, ori_w, ori_h, det_w, det_h);

    // Normalize with mean=[0.5, 0.5, 0.5], std=[0.5, 0.5, 0.5] => v * (2/255) - 1
    let mut tensor = Array4::<f32>::zeros((1, 3, det_h, det_w));
    let plane = det_h * det_w;
    let slice = tensor
        .as_slice_mut()
        .ok_or_else(|| "det tensor not contiguous".to_string())?;
    let scale = 2.0f32 / 255.0f32;
    for i in 0..plane {
        let p = i * 3;
        slice[i] = resized[p] as f32 * scale - 1.0;
        slice[plane + i] = resized[p + 1] as f32 * scale - 1.0;
        slice[2 * plane + i] = resized[p + 2] as f32 * scale - 1.0;
    }

    let input = TensorRef::from_array_view(&tensor)
        .map_err(|e| format!("failed to build det tensor: {e}"))?;
    let mut run_opts =
        RunOptions::new().map_err(|e| format!("failed to create det RunOptions: {e}"))?;
    // Keep the BFC arena active during the Det graph (avoiding per-op alloc storms),
    // then release oversized Det chunks back to the OS/CUDA allocator once the call finishes.
    let shrink_list = arena_shrinkage_list(cuda_device);
    run_opts
        .set("memory.enable_memory_arena_shrinkage", &shrink_list)
        .map_err(|e| format!("failed to set det arena shrinkage: {e}"))?;
    let outputs = session
        .run_with_options(ort::inputs![input], &run_opts)
        .map_err(|e| format!("det inference failed: {e}"))?;
    let (shape, pred) = outputs[0]
        .try_extract_tensor::<f32>()
        .map_err(|e| format!("failed to extract det output: {e}"))?;

    if shape.len() != 4 {
        return Err(format!("unexpected det output rank: {}", shape.len()));
    }
    let out_h = shape[2] as usize;
    let out_w = shape[3] as usize;
    if pred.len() < out_h * out_w {
        return Err("det output slice shorter than H*W".to_string());
    }
    let pred_map = &pred[..out_h * out_w];

    let mut mask = vec![0u8; out_h * out_w];
    for (dst, &val) in mask.iter_mut().zip(pred_map.iter()) {
        if val > params.det_thresh {
            *dst = 1;
        }
    }
    let bitmap = if params.det_use_dilation {
        dilate_2x2(&mask, out_w, out_h)
    } else {
        mask
    };

    let hulls = extract_component_hulls(&bitmap, out_w, out_h, params.det_max_candidates);
    let mut boxes = Vec::new();
    let min_size = 3.0f32;
    let scale_x = ori_w as f32 / out_w as f32;
    let scale_y = ori_h as f32 / out_h as f32;

    for hull in hulls {
        let (points, sside) = min_area_rect(&hull);
        if sside < min_size {
            continue;
        }
        let score = box_score_fast(pred_map, out_w, out_h, &points);
        if score < params.det_box_thresh {
            continue;
        }
        let Some((expanded, exp_sside)) = unclip_quad(&points, params.det_unclip_ratio) else {
            continue;
        };
        if exp_sside < min_size + 2.0 {
            continue;
        }

        // Map to ori_w x ori_h, round, order clockwise, clip to [0, ori-1], filter <= 3px
        let mut mapped: [Pt; 4] = [[0.0, 0.0]; 4];
        for (i, p) in expanded.iter().enumerate() {
            let x = (p[0] * scale_x).round().clamp(0.0, ori_w as f32);
            let y = (p[1] * scale_y).round().clamp(0.0, ori_h as f32);
            mapped[i] = [x, y];
        }
        let mut ordered = order_quad_points(mapped);
        for p in &mut ordered {
            p[0] = p[0].clamp(0.0, (ori_w - 1) as f32).trunc();
            p[1] = p[1].clamp(0.0, (ori_h - 1) as f32).trunc();
        }
        let rect_w = (ordered[0][0] - ordered[1][0]).hypot(ordered[0][1] - ordered[1][1]) as i32;
        let rect_h = (ordered[0][0] - ordered[3][0]).hypot(ordered[0][1] - ordered[3][1]) as i32;
        if rect_w <= 3 || rect_h <= 3 {
            continue;
        }
        boxes.push(ordered);
    }

    Ok(boxes)
}

fn run_cls(
    session: &mut Session,
    cuda_device: Option<i32>,
    params: &PipelineParams,
    crops: &mut [(Vec<u8>, usize, usize)],
) -> Result<(), String> {
    if crops.is_empty() {
        return Ok(());
    }
    const CLS_H: usize = 48;
    const CLS_W: usize = 192;

    let mut indices: Vec<usize> = (0..crops.len()).collect();
    indices.sort_by(|&a, &b| {
        let ra = crops[a].1 as f32 / crops[a].2.max(1) as f32;
        let rb = crops[b].1 as f32 / crops[b].2.max(1) as f32;
        ra.total_cmp(&rb)
    });

    let scale = 2.0f32 / 255.0f32;
    let batch_size = params.cls_batch_num.max(1);
    let cls_shrink_opts = if cuda_device.is_some() {
        let mut opts =
            RunOptions::new().map_err(|e| format!("failed to create cls RunOptions: {e}"))?;
        let shrink_list = arena_shrinkage_list(cuda_device);
        opts.set("memory.enable_memory_arena_shrinkage", &shrink_list)
            .map_err(|e| format!("failed to set cls arena shrinkage: {e}"))?;
        Some(opts)
    } else {
        None
    };

    let chunks: Vec<&[usize]> = indices.chunks(batch_size).collect();
    let last_chunk_idx = chunks.len().saturating_sub(1);
    for (chunk_idx, chunk) in chunks.into_iter().enumerate() {
        let bs = chunk.len();
        let mut batch = Array4::<f32>::zeros((bs, 3, CLS_H, CLS_W));
        let batch_slice = batch
            .as_slice_mut()
            .ok_or_else(|| "cls batch not contiguous".to_string())?;
        let stride_b = 3 * CLS_H * CLS_W;
        let stride_c = CLS_H * CLS_W;

        for (b_idx, &orig_idx) in chunk.iter().enumerate() {
            let (ref data, w, h) = crops[orig_idx];
            let ratio = w as f32 / h.max(1) as f32;
            let resized_w = ((CLS_H as f32 * ratio).ceil() as usize).clamp(1, CLS_W);
            let resized = resize_bilinear_3ch(data, w, h, resized_w, CLS_H);
            let b_off = b_idx * stride_b;
            for y in 0..CLS_H {
                let row_dst = y * CLS_W;
                let row_src = y * resized_w;
                for x in 0..resized_w {
                    let s = (row_src + x) * 3;
                    let d = b_off + row_dst + x;
                    batch_slice[d] = resized[s] as f32 * scale - 1.0;
                    batch_slice[d + stride_c] = resized[s + 1] as f32 * scale - 1.0;
                    batch_slice[d + 2 * stride_c] = resized[s + 2] as f32 * scale - 1.0;
                }
            }
        }

        let input = TensorRef::from_array_view(&batch)
            .map_err(|e| format!("failed to build cls tensor: {e}"))?;
        let outputs = if chunk_idx == last_chunk_idx {
            if let Some(ref opts) = cls_shrink_opts {
                session
                    .run_with_options(ort::inputs![input], opts)
                    .map_err(|e| format!("cls inference failed: {e}"))?
            } else {
                session
                    .run(ort::inputs![input])
                    .map_err(|e| format!("cls inference failed: {e}"))?
            }
        } else {
            session
                .run(ort::inputs![input])
                .map_err(|e| format!("cls inference failed: {e}"))?
        };
        let (_shape, probs) = outputs[0]
            .try_extract_tensor::<f32>()
            .map_err(|e| format!("failed to extract cls output: {e}"))?;

        for (b_idx, &orig_idx) in chunk.iter().enumerate() {
            if b_idx * 2 + 1 < probs.len() {
                let p0 = probs[b_idx * 2];
                let p180 = probs[b_idx * 2 + 1];
                if p180 > p0 && p180 > params.cls_thresh {
                    let (ref data, w, h) = crops[orig_idx];
                    let rotated = rotate180_3ch(data, w, h);
                    crops[orig_idx].0 = rotated;
                }
            }
        }
    }

    Ok(())
}

fn run_rec(
    session: &mut Session,
    cuda_device: Option<i32>,
    vocab: &[String],
    params: &PipelineParams,
    crops: &[(Vec<u8>, usize, usize)],
) -> Result<Vec<(String, f64)>, String> {
    if crops.is_empty() {
        return Ok(Vec::new());
    }
    const REC_H: usize = 48;
    const REC_BASE_W: f32 = 320.0;

    let mut indices: Vec<usize> = (0..crops.len()).collect();
    indices.sort_by(|&a, &b| {
        let ra = crops[a].1 as f32 / crops[a].2.max(1) as f32;
        let rb = crops[b].1 as f32 / crops[b].2.max(1) as f32;
        ra.total_cmp(&rb)
    });

    let mut results = vec![(String::new(), 0.0f64); crops.len()];
    let scale = 2.0f32 / 255.0f32;
    let batch_size = params.rec_batch_num.max(1);

    let mut shrink_opts =
        RunOptions::new().map_err(|e| format!("failed to create rec RunOptions: {e}"))?;
    let shrink_list = arena_shrinkage_list(cuda_device);
    shrink_opts
        .set("memory.enable_memory_arena_shrinkage", &shrink_list)
        .map_err(|e| format!("failed to set rec arena shrinkage: {e}"))?;

    let chunks: Vec<&[usize]> = indices.chunks(batch_size).collect();
    let last_chunk_idx = chunks.len().saturating_sub(1);
    for (chunk_idx, chunk) in chunks.into_iter().enumerate() {
        let bs = chunk.len();
        let mut max_wh_ratio = REC_BASE_W / REC_H as f32;
        for &orig_idx in chunk {
            let (_, w, h) = crops[orig_idx];
            let wh = w as f32 / h.max(1) as f32;
            if wh > max_wh_ratio {
                max_wh_ratio = wh;
            }
        }
        let img_w = ((REC_H as f32 * max_wh_ratio) as usize).max(1);
        let mut batch = Array4::<f32>::zeros((bs, 3, REC_H, img_w));
        let batch_slice = batch
            .as_slice_mut()
            .ok_or_else(|| "rec batch not contiguous".to_string())?;
        let stride_b = 3 * REC_H * img_w;
        let stride_c = REC_H * img_w;

        for (b_idx, &orig_idx) in chunk.iter().enumerate() {
            let (ref data, w, h) = crops[orig_idx];
            let ratio = w as f32 / h.max(1) as f32;
            let resized_w = ((REC_H as f32 * ratio).ceil() as usize).clamp(1, img_w);
            let resized = resize_bilinear_3ch(data, w, h, resized_w, REC_H);
            let b_off = b_idx * stride_b;
            for y in 0..REC_H {
                let row_dst = y * img_w;
                let row_src = y * resized_w;
                for x in 0..resized_w {
                    let s = (row_src + x) * 3;
                    let d = b_off + row_dst + x;
                    batch_slice[d] = resized[s] as f32 * scale - 1.0;
                    batch_slice[d + stride_c] = resized[s + 1] as f32 * scale - 1.0;
                    batch_slice[d + 2 * stride_c] = resized[s + 2] as f32 * scale - 1.0;
                }
            }
        }

        let input = TensorRef::from_array_view(&batch)
            .map_err(|e| format!("failed to build rec tensor: {e}"))?;
        let outputs = if chunk_idx == last_chunk_idx || img_w > 640 {
            session
                .run_with_options(ort::inputs![input], &shrink_opts)
                .map_err(|e| format!("rec inference failed: {e}"))?
        } else {
            session
                .run(ort::inputs![input])
                .map_err(|e| format!("rec inference failed: {e}"))?
        };
        let (shape, preds) = outputs[0]
            .try_extract_tensor::<f32>()
            .map_err(|e| format!("failed to extract rec output: {e}"))?;
        if shape.len() != 3 {
            return Err(format!("unexpected rec output rank: {}", shape.len()));
        }
        let seq_len = shape[1] as usize;
        let vocab_size = shape[2] as usize;
        let sample_stride = seq_len * vocab_size;

        for (b_idx, &orig_idx) in chunk.iter().enumerate() {
            let start = b_idx * sample_stride;
            let end = start + sample_stride;
            if end <= preds.len() {
                results[orig_idx] =
                    ctc_greedy_decode(&preds[start..end], seq_len, vocab_size, vocab);
            }
        }
    }

    Ok(results)
}

/// Validate a normalized `[x0, y0, x1, y1]` region box.
pub fn validate_region(region: [f64; 4]) -> Result<[f64; 4], String> {
    let [x0, y0, x1, y1] = region;
    if !x0.is_finite() || !y0.is_finite() || !x1.is_finite() || !y1.is_finite() {
        return Err("OCR region coordinates must be finite".to_string());
    }
    if !(0.0 <= x0 && x0 < x1 && x1 <= 1.0 && 0.0 <= y0 && y0 < y1 && y1 <= 1.0) {
        return Err("OCR region must be a nonempty normalized box".to_string());
    }
    Ok(region)
}

/// Borrowed 3-channel RGB image slice with explicit dimensions.
#[derive(Debug, Clone, Copy)]
pub struct RgbImageView<'a> {
    pub data: &'a [u8],
    pub width: usize,
    pub height: usize,
}

/// Recognize text lines, ruled grids, and horizontal-rule tables on an already-decoded RGB image.
///
/// Mirrors `agent/ocr_worker.py::recognize`, including ultra-tall strip tiling + `_dedup_seam_lines`
/// and normalized sub-region cropping.
pub fn recognize_rgb<D: DetRunner>(
    det_runner: &D,
    sessions: &mut RecWorkerSessions,
    vocab: &[String],
    params: &PipelineParams,
    image: RgbImageView<'_>,
    region: Option<[f64; 4]>,
) -> Result<RecognizeResponse, String> {
    let (rgb, width, height) = (image.data, image.width, image.height);
    if let Some(reg) = region {
        let [x0, y0, x1, y1] = validate_region(reg)?;
        let left = ((x0 * width as f64) as usize).min(width.saturating_sub(1));
        let top = ((y0 * height as f64) as usize).min(height.saturating_sub(1));
        let right = (left + 1).max((x1 * width as f64) as usize).min(width);
        let bottom = (top + 1).max((y1 * height as f64) as usize).min(height);
        let (crop, cw, ch) = crop_rgb(rgb, width, left, top, right, bottom);
        let mut lines = run_ppocr_on_rgb(det_runner, sessions, vocab, params, &crop, cw, ch)?;
        for line in &mut lines {
            for p in &mut line.points {
                p[0] += left as f64;
                p[1] += top as f64;
            }
        }
        let (grids, h_tables) = detect_tables_crop(&crop, cw, ch, left, top, width, height);
        return Ok(RecognizeResponse {
            lines,
            grids,
            h_tables,
            width: Some(width),
            height: Some(height),
        });
    }

    // Full-image path: check ultra-tall strip tiling condition matching ocr_worker.py line 80
    let tall_limit = ((2.6 * width as f64) as usize).max(4200);
    if height > tall_limit {
        let tile_h = ((width as f64 * 1.8) as usize).clamp(2800, 4200);
        let overlap = 240usize.min(tile_h / 10);
        let step = 1usize.max(tile_h.saturating_sub(overlap));

        let mut raw_lines = Vec::new();
        let mut grids = Vec::new();
        let mut h_tables = Vec::new();
        let mut top = 0usize;

        while top < height {
            let mut bottom = height.min(top + tile_h);
            if height - bottom < overlap && bottom < height {
                bottom = height;
            }
            let strip_h = bottom - top;
            let s_start = top * width * 3;
            let s_end = bottom * width * 3;
            let strip = &rgb[s_start..s_end];

            let mut sub_lines =
                run_ppocr_on_rgb(det_runner, sessions, vocab, params, strip, width, strip_h)?;
            for line in &mut sub_lines {
                for p in &mut line.points {
                    p[1] += top as f64;
                }
            }
            raw_lines.extend(sub_lines);

            let (g_sub, h_sub) = detect_tables_crop(strip, width, strip_h, 0, top, width, height);
            grids.extend(g_sub);
            h_tables.extend(h_sub);

            if bottom >= height {
                break;
            }
            top += step;
        }
        let lines = dedup_seam_lines(raw_lines);
        return Ok(RecognizeResponse {
            lines,
            grids,
            h_tables,
            width: Some(width),
            height: Some(height),
        });
    }

    let lines = run_ppocr_on_rgb(det_runner, sessions, vocab, params, rgb, width, height)?;
    let gray = rgb_to_gray(rgb, width, height);
    let (grids, h_tables) = detect_tables_gray(&gray, width, height);
    Ok(RecognizeResponse {
        lines,
        grids,
        h_tables,
        width: Some(width),
        height: Some(height),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ctc_decode_collapses_repeats_and_blanks() {
        let vocab = build_character_dict("铜\n铝\n1\n2\n.\n5");
        // vocab: 0=blank, 1=铜, 2=铝, 3=1, 4=2, 5=., 6=5, 7=" "
        assert_eq!(vocab.len(), 8);
        assert_eq!(vocab[0], "blank");
        assert_eq!(vocab[7], " ");

        // Sequence: blank, 铜, 铜, blank, 1, 2, ., 5, 5
        let indices = [0, 1, 1, 0, 3, 4, 5, 6, 6];
        let mut logits = vec![0.01f32; indices.len() * vocab.len()];
        for (t, &idx) in indices.iter().enumerate() {
            logits[t * vocab.len() + idx] = 0.95;
        }
        let (text, conf) = ctc_greedy_decode(&logits, indices.len(), vocab.len(), &vocab);
        assert_eq!(text, "铜12.5");
        assert!((conf - 0.95).abs() < 1e-5);
    }

    #[test]
    fn seam_dedup_keeps_longer_or_higher_confidence_line() {
        let a = OcrLine {
            points: [[10.0, 100.0], [200.0, 100.0], [200.0, 130.0], [10.0, 130.0]],
            text: "铜价".to_string(),
            confidence: 0.98,
        };
        let b = OcrLine {
            points: [[12.0, 102.0], [205.0, 102.0], [205.0, 131.0], [12.0, 131.0]],
            text: "铜价震荡".to_string(),
            confidence: 0.92,
        };
        let c = OcrLine {
            points: [[10.0, 200.0], [180.0, 200.0], [180.0, 230.0], [10.0, 230.0]],
            text: "铝库存".to_string(),
            confidence: 0.95,
        };
        let deduped = dedup_seam_lines(vec![a, b, c]);
        assert_eq!(deduped.len(), 2);
        assert_eq!(deduped[0].text, "铜价震荡");
        assert_eq!(deduped[1].text, "铝库存");
    }

    #[test]
    fn decompression_bomb_rejected_before_decode() {
        // Craft a minimal valid 1000x1000 PNG in memory, then set max_pixels = 500_000
        let img = image::RgbImage::new(1000, 1000);
        let mut buf = Vec::new();
        img.write_to(&mut Cursor::new(&mut buf), image::ImageFormat::Png)
            .unwrap();
        let err = load_rgb_from_bytes(&buf, 500_000).unwrap_err();
        assert!(err.contains("DecompressionBombError"), "err={err}");
        // Succeeds when within limit
        let (_, w, h) = load_rgb_from_bytes(&buf, 2_000_000).unwrap();
        assert_eq!((w, h), (1000, 1000));
    }

    #[test]
    fn arena_shrinkage_includes_bound_gpu_device() {
        assert_eq!(arena_shrinkage_list(None), "cpu:0");
        assert_eq!(arena_shrinkage_list(Some(0)), "cpu:0;gpu:0");
        assert_eq!(arena_shrinkage_list(Some(1)), "cpu:0;gpu:1");
    }
}
