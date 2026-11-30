//! Pure-Rust image resizing, DBNet contour/minAreaRect/unclip/box_score_fast geometry,
//! and bicubic perspective warping for PP-OCRv4.

/// 2D point `(x, y)` in float32 pixel coordinates.
pub type Pt = [f32; 2];

/// 4-corner clockwise quadrilateral `[tl, tr, br, bl]`.
pub type Quad = [Pt; 4];

/// Bilinear resize of a 3-channel (HWC) u8 image, matching OpenCV `cv2.resize(..., INTER_LINEAR)`.
pub fn resize_bilinear_3ch(
    src: &[u8],
    src_w: usize,
    src_h: usize,
    dst_w: usize,
    dst_h: usize,
) -> Vec<u8> {
    if dst_w == 0 || dst_h == 0 || src_w == 0 || src_h == 0 {
        return Vec::new();
    }
    if src_w == dst_w && src_h == dst_h {
        return src.to_vec();
    }
    let scale_x = src_w as f32 / dst_w as f32;
    let scale_y = src_h as f32 / dst_h as f32;

    // Precompute x interpolation coordinates and weights.
    let mut x0s = Vec::with_capacity(dst_w);
    let mut x1s = Vec::with_capacity(dst_w);
    let mut wxs = Vec::with_capacity(dst_w);
    for dx in 0..dst_w {
        let sx = ((dx as f32 + 0.5) * scale_x - 0.5).clamp(0.0, (src_w - 1) as f32);
        let x0 = sx.floor() as usize;
        let x1 = (x0 + 1).min(src_w - 1);
        x0s.push(x0 * 3);
        x1s.push(x1 * 3);
        wxs.push(sx - x0 as f32);
    }

    let mut dst = vec![0u8; dst_w * dst_h * 3];
    for dy in 0..dst_h {
        let sy = ((dy as f32 + 0.5) * scale_y - 0.5).clamp(0.0, (src_h - 1) as f32);
        let y0 = sy.floor() as usize;
        let y1 = (y0 + 1).min(src_h - 1);
        let wy = sy - y0 as f32;
        let wy0 = 1.0 - wy;

        let row0 = &src[y0 * src_w * 3..(y0 + 1) * src_w * 3];
        let row1 = &src[y1 * src_w * 3..(y1 + 1) * src_w * 3];
        let dst_row = &mut dst[dy * dst_w * 3..(dy + 1) * dst_w * 3];

        for dx in 0..dst_w {
            let i0 = x0s[dx];
            let i1 = x1s[dx];
            let wx = wxs[dx];
            let wx0 = 1.0 - wx;
            let w00 = wy0 * wx0;
            let w01 = wy0 * wx;
            let w10 = wy * wx0;
            let w11 = wy * wx;
            let out_i = dx * 3;
            for c in 0..3 {
                let v = row0[i0 + c] as f32 * w00
                    + row0[i1 + c] as f32 * w01
                    + row1[i0 + c] as f32 * w10
                    + row1[i1 + c] as f32 * w11;
                dst_row[out_i + c] = v.round().clamp(0.0, 255.0) as u8;
            }
        }
    }
    dst
}

/// Add constant black border around a 3-channel image (matching `cv2.copyMakeBorder(..., BORDER_CONSTANT, value=(0,0,0))`).
pub fn pad_border_3ch(
    src: &[u8],
    src_w: usize,
    src_h: usize,
    top: usize,
    bottom: usize,
    left: usize,
    right: usize,
) -> (Vec<u8>, usize, usize) {
    let new_w = src_w + left + right;
    let new_h = src_h + top + bottom;
    let mut dst = vec![0u8; new_w * new_h * 3];
    for y in 0..src_h {
        let s_off = y * src_w * 3;
        let d_off = ((y + top) * new_w + left) * 3;
        dst[d_off..d_off + src_w * 3].copy_from_slice(&src[s_off..s_off + src_w * 3]);
    }
    (dst, new_w, new_h)
}

/// Rotate a 3-channel image 90 degrees counter-clockwise (matching `np.rot90(img, 1)`).
pub fn rot90_ccw_3ch(src: &[u8], w: usize, h: usize) -> (Vec<u8>, usize, usize) {
    // dst has width = h, height = w; dst[row=w-1-x, col=y] = src[row=y, col=x]
    let dst_w = h;
    let dst_h = w;
    let mut dst = vec![0u8; dst_w * dst_h * 3];
    for y in 0..h {
        for x in 0..w {
            let s = (y * w + x) * 3;
            let dy = w - 1 - x;
            let dx = y;
            let d = (dy * dst_w + dx) * 3;
            dst[d] = src[s];
            dst[d + 1] = src[s + 1];
            dst[d + 2] = src[s + 2];
        }
    }
    (dst, dst_w, dst_h)
}

/// Rotate a 3-channel image 180 degrees (matching `cv2.rotate(img, cv2.ROTATE_180)`).
pub fn rotate180_3ch(src: &[u8], w: usize, h: usize) -> Vec<u8> {
    let n = w * h;
    let mut dst = vec![0u8; n * 3];
    for i in 0..n {
        let s = i * 3;
        let d = (n - 1 - i) * 3;
        dst[d] = src[s];
        dst[d + 1] = src[s + 1];
        dst[d + 2] = src[s + 2];
    }
    dst
}

/// 2x2 binary dilation with OpenCV anchor (1, 1): `dst[y, x] = any(src[y-1..=y, x-1..=x])`.
pub fn dilate_2x2(mask: &[u8], w: usize, h: usize) -> Vec<u8> {
    let mut out = vec![0u8; w * h];
    for y in 0..h {
        let y0 = y.saturating_sub(1);
        for x in 0..w {
            let x0 = x.saturating_sub(1);
            let v = mask[y * w + x]
                | mask[y * w + x0]
                | mask[y0 * w + x]
                | mask[y0 * w + x0];
            out[y * w + x] = v;
        }
    }
    out
}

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

/// Extract the convex hull points of every 8-connected component in a binary mask.
///
/// Using per-row `(min_x, y)` and `(max_x, y)` of each connected component preserves
/// the exact convex hull of the component's foreground pixels with minimal allocations.
pub fn extract_component_hulls(mask: &[u8], w: usize, h: usize, max_candidates: usize) -> Vec<Vec<Pt>> {
    let n = w * h;
    if n == 0 {
        return Vec::new();
    }
    let mut labels = vec![0u32; n];
    let mut parent = vec![0u32];

    for y in 0..h {
        let row_off = y * w;
        for x in 0..w {
            let idx = row_off + x;
            if mask[idx] == 0 {
                continue;
            }
            let mut best = 0u32;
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
                let nl = parent.len() as u32;
                parent.push(nl);
                labels[idx] = nl;
            } else {
                labels[idx] = best;
            }
        }
    }

    if parent.len() <= 1 {
        return Vec::new();
    }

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

    // Track per-component row spans: Vec of (y, min_x, max_x)
    let mut comp_spans: Vec<Vec<(u32, u32, u32)>> = vec![Vec::new(); num_comps];
    for y in 0..h {
        let row_off = y * w;
        let y32 = y as u32;
        for x in 0..w {
            let raw = labels[row_off + x];
            if raw == 0 {
                continue;
            }
            let cid = (root_to_id[raw as usize] - 1) as usize;
            let x32 = x as u32;
            let spans = &mut comp_spans[cid];
            if let Some(last) = spans.last_mut() {
                if last.0 == y32 {
                    if x32 > last.2 {
                        last.2 = x32;
                    }
                    continue;
                }
            }
            spans.push((y32, x32, x32));
        }
    }

    // Prioritize larger components if there are more than max_candidates (or keep first max_candidates)
    let mut indices: Vec<usize> = (0..num_comps).collect();
    if indices.len() > max_candidates {
        indices.sort_by(|&a, &b| comp_spans[b].len().cmp(&comp_spans[a].len()));
        indices.truncate(max_candidates);
    }

    let mut hulls = Vec::with_capacity(indices.len());
    for cid in indices {
        let spans = &comp_spans[cid];
        if spans.is_empty() {
            continue;
        }
        let mut pts = Vec::with_capacity(spans.len() * 2);
        for &(y, x0, x1) in spans {
            pts.push([x0 as f32, y as f32]);
            if x1 != x0 {
                pts.push([x1 as f32, y as f32]);
            }
        }
        hulls.push(convex_hull(pts));
    }
    hulls
}

#[inline]
fn cross(o: Pt, a: Pt, b: Pt) -> f64 {
    (a[0] as f64 - o[0] as f64) * (b[1] as f64 - o[1] as f64)
        - (a[1] as f64 - o[1] as f64) * (b[0] as f64 - o[0] as f64)
}

/// Andrew's monotone chain convex hull.
pub fn convex_hull(mut pts: Vec<Pt>) -> Vec<Pt> {
    if pts.len() <= 1 {
        return pts;
    }
    pts.sort_by(|a, b| {
        a[0].total_cmp(&b[0])
            .then_with(|| a[1].total_cmp(&b[1]))
    });
    pts.dedup();
    if pts.len() <= 2 {
        return pts;
    }
    let mut lower: Vec<Pt> = Vec::with_capacity(pts.len());
    for &p in &pts {
        while lower.len() >= 2 && cross(lower[lower.len() - 2], lower[lower.len() - 1], p) <= 0.0 {
            lower.pop();
        }
        lower.push(p);
    }
    let mut upper: Vec<Pt> = Vec::with_capacity(pts.len());
    for &p in pts.iter().rev() {
        while upper.len() >= 2 && cross(upper[upper.len() - 2], upper[upper.len() - 1], p) <= 0.0 {
            upper.pop();
        }
        upper.push(p);
    }
    lower.pop();
    upper.pop();
    lower.extend(upper);
    lower
}

/// Order 4 points matching `DBPostProcess::get_mini_boxes` / `order_points_clockwise` -> `[tl, tr, br, bl]`.
pub fn order_quad_points(mut pts: [Pt; 4]) -> Quad {
    pts.sort_by(|a, b| a[0].total_cmp(&b[0]).then_with(|| a[1].total_cmp(&b[1])));
    let (tl, bl) = if pts[1][1] > pts[0][1] {
        (pts[0], pts[1])
    } else {
        (pts[1], pts[0])
    };
    let (tr, br) = if pts[3][1] > pts[2][1] {
        (pts[2], pts[3])
    } else {
        (pts[3], pts[2])
    };
    [tl, tr, br, bl]
}

/// Minimum-area bounding rectangle of a convex hull, returning `(ordered_quad, min_side)`.
pub fn min_area_rect(hull: &[Pt]) -> (Quad, f32) {
    if hull.is_empty() {
        return ([[0.0, 0.0]; 4], 0.0);
    }
    if hull.len() == 1 {
        let p = hull[0];
        return ([p, p, p, p], 0.0);
    }
    if hull.len() == 2 {
        let (a, b) = (hull[0], hull[1]);
        let q = order_quad_points([a, b, b, a]);
        return (q, 0.0);
    }

    let n = hull.len();
    let mut best_area = f64::INFINITY;
    let mut best_rect = [[0.0f32; 2]; 4];
    let mut best_min_side = 0.0f32;

    for i in 0..n {
        let p0 = hull[i];
        let p1 = hull[(i + 1) % n];
        let dx = (p1[0] - p0[0]) as f64;
        let dy = (p1[1] - p0[1]) as f64;
        let len = (dx * dx + dy * dy).sqrt();
        if len < 1e-9 {
            continue;
        }
        let ux = dx / len;
        let uy = dy / len;
        let vx = -uy;
        let vy = ux;

        let mut min_u = f64::INFINITY;
        let mut max_u = f64::NEG_INFINITY;
        let mut min_v = f64::INFINITY;
        let mut max_v = f64::NEG_INFINITY;

        for &p in hull {
            let px = p[0] as f64;
            let py = p[1] as f64;
            let u = px * ux + py * uy;
            let v = px * vx + py * vy;
            if u < min_u {
                min_u = u;
            }
            if u > max_u {
                max_u = u;
            }
            if v < min_v {
                min_v = v;
            }
            if v > max_v {
                max_v = v;
            }
        }
        let w = max_u - min_u;
        let h = max_v - min_v;
        let area = w * h;
        if area < best_area {
            best_area = area;
            best_min_side = w.min(h) as f32;
            let c = |u: f64, v: f64| -> Pt {
                [(u * ux + v * vx) as f32, (u * uy + v * vy) as f32]
            };
            best_rect = [
                c(min_u, min_v),
                c(max_u, min_v),
                c(max_u, max_v),
                c(min_u, max_v),
            ];
        }
    }

    (order_quad_points(best_rect), best_min_side)
}

/// Fast polygon mean score inside a quad on the DBNet probability map, matching `DBPostProcess::box_score_fast`.
pub fn box_score_fast(pred: &[f32], w: usize, h: usize, quad: &Quad) -> f32 {
    if w == 0 || h == 0 {
        return 0.0;
    }
    let wf = (w - 1) as f32;
    let hf = (h - 1) as f32;
    let xmin = quad
        .iter()
        .map(|p| p[0])
        .fold(f32::INFINITY, f32::min)
        .floor()
        .clamp(0.0, wf) as usize;
    let xmax = quad
        .iter()
        .map(|p| p[0])
        .fold(f32::NEG_INFINITY, f32::max)
        .ceil()
        .clamp(0.0, wf) as usize;
    let ymin = quad
        .iter()
        .map(|p| p[1])
        .fold(f32::INFINITY, f32::min)
        .floor()
        .clamp(0.0, hf) as usize;
    let ymax = quad
        .iter()
        .map(|p| p[1])
        .fold(f32::NEG_INFINITY, f32::max)
        .ceil()
        .clamp(0.0, hf) as usize;

    // Integer-truncated vertices like `box.astype(np.int32)` in cv2.fillPoly
    let poly: [[f32; 2]; 4] = [
        [quad[0][0].trunc(), quad[0][1].trunc()],
        [quad[1][0].trunc(), quad[1][1].trunc()],
        [quad[2][0].trunc(), quad[2][1].trunc()],
        [quad[3][0].trunc(), quad[3][1].trunc()],
    ];

    let mut sum = 0.0f64;
    let mut count = 0usize;
    let mut xs = [0.0f32; 4];

    for y in ymin..=ymax {
        let yf = y as f32;
        let mut n_inter = 0usize;
        for i in 0..4 {
            let a = poly[i];
            let b = poly[(i + 1) % 4];
            if (a[1] <= yf && b[1] > yf) || (b[1] <= yf && a[1] > yf) {
                let t = (yf - a[1]) / (b[1] - a[1]);
                xs[n_inter] = a[0] + t * (b[0] - a[0]);
                n_inter += 1;
            }
        }
        if n_inter >= 2 {
            xs[..n_inter].sort_by(|a, b| a.total_cmp(b));
            let x_start = (xs[0].ceil() as isize).clamp(xmin as isize, xmax as isize) as usize;
            let x_end = (xs[n_inter - 1].floor() as isize).clamp(xmin as isize, xmax as isize) as usize;
            if x_start <= x_end {
                let row = &pred[y * w..(y + 1) * w];
                for &val in &row[x_start..=x_end] {
                    sum += val as f64;
                    count += 1;
                }
            }
        } else if y == ymin || y == ymax {
            // Include horizontal top/bottom edge pixels matching cv2.fillPoly
            let mut e_min = f32::INFINITY;
            let mut e_max = f32::NEG_INFINITY;
            for i in 0..4 {
                let a = poly[i];
                let b = poly[(i + 1) % 4];
                if (a[1] - yf).abs() < 0.5 && (b[1] - yf).abs() < 0.5 {
                    e_min = e_min.min(a[0].min(b[0]));
                    e_max = e_max.max(a[0].max(b[0]));
                }
            }
            if e_min <= e_max {
                let x_start = (e_min.floor() as isize).clamp(xmin as isize, xmax as isize) as usize;
                let x_end = (e_max.ceil() as isize).clamp(xmin as isize, xmax as isize) as usize;
                let row = &pred[y * w..(y + 1) * w];
                for &val in &row[x_start..=x_end] {
                    sum += val as f64;
                    count += 1;
                }
            }
        }
    }

    if count == 0 {
        // Fallback: evaluate at quad vertices/centroid
        for p in quad {
            let x = (p[0].round() as isize).clamp(0, (w - 1) as isize) as usize;
            let y = (p[1].round() as isize).clamp(0, (h - 1) as isize) as usize;
            sum += pred[y * w + x] as f64;
            count += 1;
        }
    }
    (sum / count as f64) as f32
}

/// Expand a rectangular quad outward by `area * unclip_ratio / perimeter` along its edges,
/// returning `(expanded_ordered_quad, expanded_min_side)`.
pub fn unclip_quad(quad: &Quad, unclip_ratio: f32) -> Option<(Quad, f32)> {
    let tl = quad[0];
    let tr = quad[1];
    let br = quad[2];
    let bl = quad[3];

    let wx = (tr[0] - tl[0]) as f64;
    let wy = (tr[1] - tl[1]) as f64;
    let w = (wx * wx + wy * wy).sqrt();

    let hx = (bl[0] - tl[0]) as f64;
    let hy = (bl[1] - tl[1]) as f64;
    let h = (hx * hx + hy * hy).sqrt();

    if w < 1e-6 || h < 1e-6 {
        return None;
    }

    // Exact area via shoelace (handles any slight non-orthogonality) & perimeter
    let e0 = w;
    let e1 = (((br[0] - tr[0]) as f64).hypot((br[1] - tr[1]) as f64)).max(1e-6);
    let e2 = (((bl[0] - br[0]) as f64).hypot((bl[1] - br[1]) as f64)).max(1e-6);
    let e3 = h;
    let perim = e0 + e1 + e2 + e3;
    let area = 0.5
        * ((tl[0] as f64 * tr[1] as f64 - tr[0] as f64 * tl[1] as f64)
            + (tr[0] as f64 * br[1] as f64 - br[0] as f64 * tr[1] as f64)
            + (br[0] as f64 * bl[1] as f64 - bl[0] as f64 * br[1] as f64)
            + (bl[0] as f64 * tl[1] as f64 - tl[0] as f64 * bl[1] as f64))
        .abs();

    if perim < 1e-6 || area < 1e-6 {
        return None;
    }

    let d = area * (unclip_ratio as f64) / perim;
    let ux = wx / w;
    let uy = wy / w;
    let vx = hx / h;
    let vy = hy / h;

    let expanded = [
        [
            (tl[0] as f64 - ux * d - vx * d) as f32,
            (tl[1] as f64 - uy * d - vy * d) as f32,
        ],
        [
            (tr[0] as f64 + ux * d - vx * d) as f32,
            (tr[1] as f64 + uy * d - vy * d) as f32,
        ],
        [
            (br[0] as f64 + ux * d + vx * d) as f32,
            (br[1] as f64 + uy * d + vy * d) as f32,
        ],
        [
            (bl[0] as f64 - ux * d + vx * d) as f32,
            (bl[1] as f64 - uy * d + vy * d) as f32,
        ],
    ];
    let sside = (w + 2.0 * d).min(h + 2.0 * d) as f32;
    Some((order_quad_points(expanded), sside))
}

/// Solve 3x3 homography mapping `src` quad to `dst` quad (solving 8x8 linear system).
fn solve_homography(src: [Pt; 4], dst: [Pt; 4]) -> Option<[f64; 9]> {
    let mut a = [[0.0f64; 9]; 8];
    for i in 0..4 {
        let sx = src[i][0] as f64;
        let sy = src[i][1] as f64;
        let dx = dst[i][0] as f64;
        let dy = dst[i][1] as f64;
        a[2 * i] = [sx, sy, 1.0, 0.0, 0.0, 0.0, -dx * sx, -dx * sy, dx];
        a[2 * i + 1] = [0.0, 0.0, 0.0, sx, sy, 1.0, -dy * sx, -dy * sy, dy];
    }

    // Gaussian elimination with partial pivoting
    for col in 0..8 {
        let mut pivot = col;
        let mut max_val = a[col][col].abs();
        for (row, row_vals) in a.iter().enumerate().skip(col + 1) {
            if row_vals[col].abs() > max_val {
                max_val = row_vals[col].abs();
                pivot = row;
            }
        }
        if max_val < 1e-12 {
            return None;
        }
        if pivot != col {
            a.swap(col, pivot);
        }
        let diag = a[col][col];
        for v in a[col].iter_mut().skip(col) {
            *v /= diag;
        }
        for row in 0..8 {
            if row == col {
                continue;
            }
            let factor = a[row][col];
            if factor.abs() < 1e-15 {
                continue;
            }
            let pivot_row = a[col];
            for (v, &pv) in a[row][col..9].iter_mut().zip(&pivot_row[col..9]) {
                *v -= factor * pv;
            }
        }
    }

    Some([
        a[0][8], a[1][8], a[2][8], a[3][8], a[4][8], a[5][8], a[6][8], a[7][8], 1.0,
    ])
}

/// OpenCV cubic interpolation weight (`A = -0.75`).
#[inline]
fn cubic_weights(t: f32) -> [f32; 4] {
    const A: f32 = -0.75;
    let w0 = ((A * (t + 1.0) - 5.0 * A) * (t + 1.0) + 8.0 * A) * (t + 1.0) - 4.0 * A;
    let w1 = ((A + 2.0) * t - (A + 3.0)) * t * t + 1.0;
    let t1 = 1.0 - t;
    let w2 = ((A + 2.0) * t1 - (A + 3.0)) * t1 * t1 + 1.0;
    let w3 = 1.0 - w0 - w1 - w2;
    [w0, w1, w2, w3]
}

/// Perspective-warp a quad crop from a 3-channel image using bicubic interpolation and
/// `BORDER_REPLICATE`, matching `RapidOCR::get_crop_img_list`.
pub fn warp_perspective_crop(
    img: &[u8],
    img_w: usize,
    img_h: usize,
    points: &Quad,
) -> Option<(Vec<u8>, usize, usize)> {
    let w0 = (points[0][0] - points[1][0]).hypot(points[0][1] - points[1][1]);
    let w1 = (points[2][0] - points[3][0]).hypot(points[2][1] - points[3][1]);
    let h0 = (points[0][0] - points[3][0]).hypot(points[0][1] - points[3][1]);
    let h1 = (points[1][0] - points[2][0]).hypot(points[1][1] - points[2][1]);
    let crop_w = w0.max(w1) as usize;
    let crop_h = h0.max(h1) as usize;
    if crop_w == 0 || crop_h == 0 {
        return None;
    }

    let dst_pts: [Pt; 4] = [
        [0.0, 0.0],
        [crop_w as f32, 0.0],
        [crop_w as f32, crop_h as f32],
        [0.0, crop_h as f32],
    ];
    // Compute inverse homography directly: dst -> src
    let inv_h = solve_homography(dst_pts, *points)?;

    let mut dst = vec![0u8; crop_w * crop_h * 3];
    let max_x = (img_w - 1) as isize;
    let max_y = (img_h - 1) as isize;

    for dy in 0..crop_h {
        let yf = dy as f64;
        for dx in 0..crop_w {
            let xf = dx as f64;
            let denom = inv_h[6] * xf + inv_h[7] * yf + inv_h[8];
            if denom.abs() < 1e-12 {
                continue;
            }
            let sx = ((inv_h[0] * xf + inv_h[1] * yf + inv_h[2]) / denom) as f32;
            let sy = ((inv_h[3] * xf + inv_h[4] * yf + inv_h[5]) / denom) as f32;

            let ix = sx.floor() as isize;
            let iy = sy.floor() as isize;
            let fx = sx - ix as f32;
            let fy = sy - iy as f32;
            let wx = cubic_weights(fx);
            let wy = cubic_weights(fy);

            let mut acc = [0.0f32; 3];
            for (ky, &wy_k) in wy.iter().enumerate() {
                let yy = (iy - 1 + ky as isize).clamp(0, max_y) as usize;
                let row_off = yy * img_w * 3;
                for (kx, &wx_k) in wx.iter().enumerate() {
                    let xx = (ix - 1 + kx as isize).clamp(0, max_x) as usize;
                    let w_xy = wy_k * wx_k;
                    let p_off = row_off + xx * 3;
                    acc[0] += img[p_off] as f32 * w_xy;
                    acc[1] += img[p_off + 1] as f32 * w_xy;
                    acc[2] += img[p_off + 2] as f32 * w_xy;
                }
            }
            let out_off = (dy * crop_w + dx) * 3;
            dst[out_off] = acc[0].round().clamp(0.0, 255.0) as u8;
            dst[out_off + 1] = acc[1].round().clamp(0.0, 255.0) as u8;
            dst[out_off + 2] = acc[2].round().clamp(0.0, 255.0) as u8;
        }
    }

    if (crop_h as f32) / (crop_w as f32) >= 1.5 {
        Some(rot90_ccw_3ch(&dst, crop_w, crop_h))
    } else {
        Some((dst, crop_w, crop_h))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn min_area_rect_and_unclip_axis_aligned() {
        let hull = vec![[10.0, 20.0], [110.0, 20.0], [110.0, 40.0], [10.0, 40.0]];
        let (quad, sside) = min_area_rect(&hull);
        assert!((sside - 20.0).abs() < 1e-3);
        assert!((quad[0][0] - 10.0).abs() < 1e-3);
        assert!((quad[0][1] - 20.0).abs() < 1e-3);
        assert!((quad[2][0] - 110.0).abs() < 1e-3);
        assert!((quad[2][1] - 40.0).abs() < 1e-3);

        // distance = (100 * 20) * 1.6 / (2 * 120) = 13.333...
        let (exp, exp_sside) = unclip_quad(&quad, 1.6).unwrap();
        let d = 2000.0 * 1.6 / 240.0;
        assert!((exp_sside - (20.0 + 2.0 * d)).abs() < 1e-2);
        assert!((exp[0][0] - (10.0 - d)).abs() < 1e-2);
        assert!((exp[2][1] - (40.0 + d)).abs() < 1e-2);
    }

    #[test]
    fn box_score_fast_averages_probability_map() {
        let (w, h) = (40, 20);
        let mut pred = vec![0.1f32; w * h];
        for y in 5..=12 {
            for x in 10..=30 {
                pred[y * w + x] = 0.85;
            }
        }
        let quad: Quad = [[10.0, 5.0], [30.0, 5.0], [30.0, 12.0], [10.0, 12.0]];
        let score = box_score_fast(&pred, w, h, &quad);
        assert!((score - 0.85).abs() < 0.02, "score={score}");
    }

    #[test]
    fn warp_perspective_preserves_axis_aligned_crop() {
        let (w, h) = (50, 30);
        let mut img = vec![200u8; w * h * 3];
        for y in 10..20 {
            for x in 5..35 {
                let off = (y * w + x) * 3;
                img[off] = 40;
                img[off + 1] = 80;
                img[off + 2] = 120;
            }
        }
        let quad: Quad = [[5.0, 10.0], [35.0, 10.0], [35.0, 20.0], [5.0, 20.0]];
        let (crop, cw, ch) = warp_perspective_crop(&img, w, h, &quad).unwrap();
        assert_eq!((cw, ch), (30, 10));
        // Interior pixel should match exact color
        let mid = (5 * cw + 15) * 3;
        assert_eq!(&crop[mid..mid + 3], &[40, 80, 120]);
    }
}
