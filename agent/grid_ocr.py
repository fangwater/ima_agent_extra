"""OpenCV table-rule candidates, run only inside the OCR environment."""
import cv2


def _positions(counts, threshold):
    groups = []
    for i, count in enumerate(counts):
        if count < threshold:
            continue
        if not groups or i > groups[-1][-1] + 1:
            groups.append([])
        groups[-1].append(i)
    return [sum(group) // len(group) for group in groups]


def _components(mask):
    return cv2.connectedComponentsWithStats(mask)[2][1:]


def detect_tables(source):
    """Return ruled grids and separate horizontal-rule zones from a path or grayscale image."""
    image = source if hasattr(source, 'shape') else cv2.imread(str(source), cv2.IMREAD_GRAYSCALE)
    if image is None or not image.size:
        return [], []
    h, w = image.shape
    binary = cv2.threshold(image, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    horiz = cv2.morphologyEx(binary, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, w//35), 1)))
    vert = cv2.morphologyEx(binary, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(20, h//50))))
    min_row_gap = max(8, int(h * .007))
    grids = []
    for x, y, cw, ch, _ in _components(cv2.bitwise_or(horiz, vert)):
        if cw < w*.1 or ch < h*.03:
            continue
        xs = _positions((vert[y:y+ch, x:x+cw] > 0).sum(axis=0), ch*.6)
        ys = _positions((horiz[y:y+ch, x:x+cw] > 0).sum(axis=1), cw*.6)
        if (len(xs) >= 3 and len(ys) >= 3
                and all(b-a >= w*.025 for a, b in zip(xs, xs[1:]))
                and all(b-a >= min_row_gap for a, b in zip(ys, ys[1:]))):
            grids.append({'bbox': [x/w, y/h, (x+cw)/w, (y+ch)/h],
                          'xs': [(x+k)/w for k in xs], 'ys': [(y+k)/h for k in ys]})

    bands = []
    for x, y, cw, ch, area in sorted(_components(horiz), key=lambda comp: (comp[1], comp[0])):
        if cw < w*.4 or ch > max(8, int(h*.012)) or area < cw*.8:
            continue
        left, right = x/w, (x+cw)/w
        center = (y + (ch-1)//2) / h
        if any(box[1] <= center <= box[3]
               and min(right, box[2]) - max(left, box[0]) >= (right-left)*.85
               for box in (grid['bbox'] for grid in grids)):
            continue
        for band in bands:
            first_left, first_right, _ = band[0]
            if abs(left-first_left) <= .05 and abs(right-first_right) <= .05:
                if center - band[-1][2] >= min_row_gap/h:
                    band.append((left, right, center))
                break
        else:
            bands.append([(left, right, center)])
    h_tables = [
        {'bbox': [min(left for left, _, _ in band), band[0][2],
                  max(right for _, right, _ in band), band[-1][2]],
         'ys': [center for _, _, center in band]}
        for band in bands if len(band) >= 3
    ]
    return grids, h_tables


def detect(path):
    """Return only full ruled grids in the original response format."""
    return detect_tables(path)[0]


def detect_three_line_zones(path):
    return detect_tables(path)[1]
