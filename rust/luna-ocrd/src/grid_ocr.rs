//! Pure-Rust port of `agent/grid_ocr.py::detect_tables`.
//!
//! Detects full ruled grids (`grids`) and borderless horizontal-rule zones (`h_tables`)
//! using Otsu binarization, 1D horizontal/vertical morphological openings, 8-connected
//! component analysis, and rule-band clustering.

use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct GridTable {
    pub bbox: [f64; 4],
    pub xs: Vec<f64>,
    pub ys: Vec<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct HorizontalTable {
    pub bbox: [f64; 4],
    pub ys: Vec<f64>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct ComponentStat {
    x: usize,
    y: usize,
    w: usize,
    h: usize,
    area: usize,
}

/// Convert RGB bytes (len = 3 * w * h) to grayscale matching OpenCV `COLOR_RGB2GRAY`.
pub fn rgb_to_gray(rgb: &[u8], w: usize, h: usize) -> Vec<u8> {
    let n = w * h;
    let mut gray = Vec::with_capacity(n);
    for px in rgb.as_chunks::<3>().0 {
        // OpenCV exact fixed-point RGB2GRAY weights: 0.299*R + 0.587*G + 0.114*B
        let v = (77u32 * px[0] as u32 + 150u32 * px[1] as u32 + 29u32 * px[2] as u32 + 128) >> 8;
        gray.push(v as u8);
    }
    gray
}

/// Compute Otsu threshold value matching OpenCV `getThreshVal_Otsu_8u`.
pub fn otsu_threshold(gray: &[u8]) -> u8 {
    if gray.is_empty() {
        return 0;
    }
    let mut hist = [0u64; 256];
    for &p in gray {
        hist[p as usize] += 1;
    }
    let total = gray.len() as f64;
    let scale = 1.0 / total;
    let mut mu = 0.0f64;
    for (i, &c) in hist.iter().enumerate() {
        mu += (i as f64) * (c as f64);
    }
    mu *= scale;

    let mut q1 = 0.0f64;
    let mut mu1 = 0.0f64;
    let mut max_sigma = -1.0f64;
    let mut max_val = 0u8;

    for (i, &c) in hist.iter().enumerate() {
        let p_i = (c as f64) * scale;
        let mu1_num = mu1 * q1 + (i as f64) * p_i;
        q1 += p_i;
        let q2 = 1.0 - q1;

        if q1.min(q2) < 1e-6 || q1.max(q2) > 1.0 - 1e-6 {
            if q1 > 0.0 {
                mu1 = mu1_num / q1;
            }
            continue;
        }
        mu1 = mu1_num / q1;
        let mu2 = (mu - q1 * mu1) / q2;
        let diff = mu1 - mu2;
        let sigma = q1 * q2 * diff * diff;
        if sigma > max_sigma {
            max_sigma = sigma;
            max_val = i as u8;
        }
    }
    max_val
}

/// 1D horizontal binary opening with flat structuring element of length `klen`.
/// Equivalent to keeping every contiguous horizontal run of non-zero pixels with length >= `klen`.
fn morph_open_horizontal(binary: &[u8], w: usize, h: usize, klen: usize) -> Vec<u8> {
    let mut out = vec![0u8; w * h];
    if klen == 0 || w < klen {
        return out;
    }
    for y in 0..h {
        let row = &binary[y * w..(y + 1) * w];
        let out_row = &mut out[y * w..(y + 1) * w];
        let mut x = 0;
        while x < w {
            if row[x] == 0 {
                x += 1;
                continue;
            }
            let start = x;
            while x < w && row[x] != 0 {
                x += 1;
            }
            if x - start >= klen {
                out_row[start..x].fill(255);
            }
        }
    }
    out
}

/// 1D vertical binary opening with flat structuring element of length `klen`.
/// Equivalent to keeping every contiguous vertical run of non-zero pixels with length >= `klen`.
fn morph_open_vertical(binary: &[u8], w: usize, h: usize, klen: usize) -> Vec<u8> {
    let mut out = vec![0u8; w * h];
    if klen == 0 || h < klen {
        return out;
    }
    for x in 0..w {
        let mut y = 0;
        while y < h {
            if binary[y * w + x] == 0 {
                y += 1;
                continue;
            }
            let start = y;
            while y < h && binary[y * w + x] != 0 {
                y += 1;
            }
            if y - start >= klen {
                for yy in start..y {
                    out[yy * w + x] = 255;
                }
            }
        }
    }
    out
}

/// Disjoint-set find with path halving.
#[inline]
fn uf_find(parent: &mut [u32], mut x: u32) -> u32 {
    while parent[x as usize] != x {
        let p = parent[x as usize];
        parent[x as usize] = parent[p as usize];
        x = parent[x as usize];
    }
    x
}

#[inline]
fn uf_union(parent: &mut [u32], a: u32, b: u32) -> u32 {
    let ra = uf_find(parent, a);
    let rb = uf_find(parent, b);
    if ra == rb {
        ra
    } else if ra < rb {
        parent[rb as usize] = ra;
        ra
    } else {
        parent[ra as usize] = rb;
        rb
    }
}

/// 8-connected components with bounding boxes and pixel areas (matching `cv2.connectedComponentsWithStats`).
fn connected_components_8(mask: &[u8], w: usize, h: usize) -> Vec<ComponentStat> {
    let n = w * h;
    if n == 0 {
        return Vec::new();
    }
    let mut labels = vec![0u32; n];
    let mut parent = vec![0u32]; // label 0 = background

    for y in 0..h {
        let row_off = y * w;
        for x in 0..w {
            let idx = row_off + x;
            if mask[idx] == 0 {
                continue;
            }
            let mut best = 0u32;
            // Check 4 previously visited 8-neighbors: (x-1, y), (x-1, y-1), (x, y-1), (x+1, y-1)
            if x > 0 {
                let l = labels[idx - 1];
                if l != 0 {
                    best = l;
                }
            }
            if y > 0 {
                let up = row_off - w + x;
                if x > 0 {
                    let l = labels[up - 1];
                    if l != 0 {
                        best = if best == 0 { l } else { uf_union(&mut parent, best, l) };
                    }
                }
                let l = labels[up];
                if l != 0 {
                    best = if best == 0 { l } else { uf_union(&mut parent, best, l) };
                }
                if x + 1 < w {
                    let l = labels[up + 1];
                    if l != 0 {
                        best = if best == 0 { l } else { uf_union(&mut parent, best, l) };
                    }
                }
            }
            if best == 0 {
                let new_label = parent.len() as u32;
                parent.push(new_label);
                labels[idx] = new_label;
            } else {
                labels[idx] = best;
            }
        }
    }

    if parent.len() <= 1 {
        return Vec::new();
    }

    // Flatten union-find and remap to contiguous 1..=num_comps
    let mut root_to_id = vec![0u32; parent.len()];
    let mut num_comps = 0usize;
    for i in 1..parent.len() {
        let r = uf_find(&mut parent, i as u32) as usize;
        if root_to_id[r] == 0 {
            num_comps += 1;
            root_to_id[r] = num_comps as u32;
        }
        root_to_id[i] = root_to_id[r];
    }

    let mut min_x = vec![usize::MAX; num_comps];
    let mut min_y = vec![usize::MAX; num_comps];
    let mut max_x = vec![0usize; num_comps];
    let mut max_y = vec![0usize; num_comps];
    let mut area = vec![0usize; num_comps];

    for y in 0..h {
        let row_off = y * w;
        for x in 0..w {
            let raw = labels[row_off + x];
            if raw == 0 {
                continue;
            }
            let cid = (root_to_id[raw as usize] - 1) as usize;
            if x < min_x[cid] {
                min_x[cid] = x;
            }
            if x > max_x[cid] {
                max_x[cid] = x;
            }
            if y < min_y[cid] {
                min_y[cid] = y;
            }
            if y > max_y[cid] {
                max_y[cid] = y;
            }
            area[cid] += 1;
        }
    }

    (0..num_comps)
        .filter(|&i| area[i] > 0)
        .map(|i| ComponentStat {
            x: min_x[i],
            y: min_y[i],
            w: max_x[i] - min_x[i] + 1,
            h: max_y[i] - min_y[i] + 1,
            area: area[i],
        })
        .collect()
}

fn positions(counts: &[usize], threshold: f64) -> Vec<usize> {
    let mut groups: Vec<(usize, usize, usize)> = Vec::new(); // (sum, len, last_i)
    for (i, &count) in counts.iter().enumerate() {
        if (count as f64) < threshold {
            continue;
        }
        if let Some(last) = groups.last_mut() {
            if i <= last.2 + 1 {
                last.0 += i;
                last.1 += 1;
                last.2 = i;
                continue;
            }
        }
        groups.push((i, 1, i));
    }
    groups.into_iter().map(|(s, len, _)| s / len).collect()
}

/// Detect ruled grids and borderless horizontal-rule tables from a grayscale image buffer.
pub fn detect_tables_gray(gray: &[u8], w: usize, h: usize) -> (Vec<GridTable>, Vec<HorizontalTable>) {
    if w == 0 || h == 0 || gray.len() != w * h {
        return (Vec::new(), Vec::new());
    }
    let thresh = otsu_threshold(gray);
    let mut binary = vec![0u8; w * h];
    for (dst, &src) in binary.iter_mut().zip(gray.iter()) {
        *dst = if src > thresh { 0 } else { 255 };
    }

    let horiz_k = 20usize.max(w / 35);
    let vert_k = 20usize.max(h / 50);
    let horiz = morph_open_horizontal(&binary, w, h, horiz_k);
    let vert = morph_open_vertical(&binary, w, h, vert_k);

    let mut combined = vec![0u8; w * h];
    for i in 0..w * h {
        combined[i] = horiz[i] | vert[i];
    }

    let wf = w as f64;
    let hf = h as f64;
    let min_row_gap = 8usize.max((hf * 0.007) as usize);

    let mut grids = Vec::new();
    for comp in connected_components_8(&combined, w, h) {
        if (comp.w as f64) < wf * 0.1 || (comp.h as f64) < hf * 0.03 {
            continue;
        }
        let mut col_counts = vec![0usize; comp.w];
        let mut row_counts = vec![0usize; comp.h];
        for (dy, row_count) in row_counts.iter_mut().enumerate().take(comp.h) {
            let row_off = (comp.y + dy) * w + comp.x;
            for (dx, col_count) in col_counts.iter_mut().enumerate().take(comp.w) {
                if vert[row_off + dx] > 0 {
                    *col_count += 1;
                }
                if horiz[row_off + dx] > 0 {
                    *row_count += 1;
                }
            }
        }
        let xs = positions(&col_counts, (comp.h as f64) * 0.6);
        let ys = positions(&row_counts, (comp.w as f64) * 0.6);
        if xs.len() >= 3
            && ys.len() >= 3
            && xs.windows(2).all(|p| (p[1] - p[0]) as f64 >= wf * 0.025)
            && ys.windows(2).all(|p| p[1] - p[0] >= min_row_gap)
        {
            grids.push(GridTable {
                bbox: [
                    comp.x as f64 / wf,
                    comp.y as f64 / hf,
                    (comp.x + comp.w) as f64 / wf,
                    (comp.y + comp.h) as f64 / hf,
                ],
                xs: xs.into_iter().map(|k| (comp.x + k) as f64 / wf).collect(),
                ys: ys.into_iter().map(|k| (comp.y + k) as f64 / hf).collect(),
            });
        }
    }

    let mut h_comps = connected_components_8(&horiz, w, h);
    h_comps.sort_by_key(|c| (c.y, c.x));

    let max_h_rule_thickness = 8usize.max((hf * 0.012) as usize);
    let min_row_gap_norm = min_row_gap as f64 / hf;
    let mut bands: Vec<Vec<(f64, f64, f64)>> = Vec::new();

    for comp in h_comps {
        if (comp.w as f64) < wf * 0.4
            || comp.h > max_h_rule_thickness
            || (comp.area as f64) < (comp.w as f64) * 0.8
        {
            continue;
        }
        let left = comp.x as f64 / wf;
        let right = (comp.x + comp.w) as f64 / wf;
        let center = (comp.y + (comp.h.saturating_sub(1)) / 2) as f64 / hf;

        let overlaps_grid = grids.iter().any(|g| {
            let b = g.bbox;
            b[1] <= center
                && center <= b[3]
                && (right.min(b[2]) - left.max(b[0])) >= (right - left) * 0.85
        });
        if overlaps_grid {
            continue;
        }

        let mut matched = false;
        for band in &mut bands {
            let (first_left, first_right, _) = band[0];
            if (left - first_left).abs() <= 0.05 && (right - first_right).abs() <= 0.05 {
                if center - band.last().unwrap().2 >= min_row_gap_norm {
                    band.push((left, right, center));
                }
                matched = true;
                break;
            }
        }
        if !matched {
            bands.push(vec![(left, right, center)]);
        }
    }

    let h_tables = bands
        .into_iter()
        .filter(|b| b.len() >= 3)
        .map(|band| {
            let min_left = band
                .iter()
                .map(|&(l, _, _)| l)
                .fold(f64::INFINITY, f64::min);
            let max_right = band
                .iter()
                .map(|&(_, r, _)| r)
                .fold(f64::NEG_INFINITY, f64::max);
            let y0 = band.first().unwrap().2;
            let y1 = band.last().unwrap().2;
            HorizontalTable {
                bbox: [min_left, y0, max_right, y1],
                ys: band.into_iter().map(|(_, _, c)| c).collect(),
            }
        })
        .collect();

    (grids, h_tables)
}

/// Detect tables in a cropped RGB region and project normalized coordinates back to the full page.
pub fn detect_tables_crop(
    crop_rgb: &[u8],
    crop_w: usize,
    crop_h: usize,
    left: usize,
    top: usize,
    full_w: usize,
    full_h: usize,
) -> (Vec<GridTable>, Vec<HorizontalTable>) {
    let gray = rgb_to_gray(crop_rgb, crop_w, crop_h);
    let (mut grids, mut h_tables) = detect_tables_gray(&gray, crop_w, crop_h);
    let map_x = |v: f64| (left as f64 + v * crop_w as f64) / full_w as f64;
    let map_y = |v: f64| (top as f64 + v * crop_h as f64) / full_h as f64;

    for g in &mut grids {
        g.bbox = [
            map_x(g.bbox[0]),
            map_y(g.bbox[1]),
            map_x(g.bbox[2]),
            map_y(g.bbox[3]),
        ];
        g.xs = g.xs.iter().map(|&v| map_x(v)).collect();
        g.ys = g.ys.iter().map(|&v| map_y(v)).collect();
    }
    for ht in &mut h_tables {
        ht.bbox = [
            map_x(ht.bbox[0]),
            map_y(ht.bbox[1]),
            map_x(ht.bbox[2]),
            map_y(ht.bbox[3]),
        ];
        ht.ys = ht.ys.iter().map(|&v| map_y(v)).collect();
    }
    (grids, h_tables)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn detects_three_line_horizontal_table() {
        let (w, h) = (900usize, 450usize);
        let mut gray = vec![255u8; w * h];
        for &y in &[40usize, 135, 410] {
            for dy in 0..3 {
                for x in 70..=835 {
                    gray[(y + dy) * w + x] = 0;
                }
            }
        }
        let (grids, h_tables) = detect_tables_gray(&gray, w, h);
        assert!(grids.is_empty());
        assert_eq!(h_tables.len(), 1);
        assert_eq!(h_tables[0].ys.len(), 3);
        assert!((h_tables[0].bbox[0] - 70.0 / 900.0).abs() < 0.005);
        assert!((h_tables[0].bbox[2] - 836.0 / 900.0).abs() < 0.005);
    }

    #[test]
    fn detects_dense_ruled_grid() {
        let (w, h) = (1200usize, 1000usize);
        let mut gray = vec![255u8; w * h];
        for y in (110..=830).step_by(9) {
            for dy in 0..2 {
                for x in 140..=970 {
                    gray[(y + dy) * w + x] = 0;
                }
            }
        }
        for &x in &[140usize, 340, 590, 800, 970] {
            for dx in 0..2 {
                for y in 110..=830 {
                    gray[y * w + (x + dx)] = 0;
                }
            }
        }
        let (grids, h_tables) = detect_tables_gray(&gray, w, h);
        assert_eq!(grids.len(), 1);
        assert!(h_tables.is_empty());
        assert_eq!(grids[0].xs.len(), 5);
        assert_eq!(grids[0].ys.len(), 81);
        assert!((grids[0].xs[0] - 140.0 / 1200.0).abs() < 0.003);
        assert!((grids[0].ys.last().unwrap() - 0.83).abs() < 0.003);
    }
}
