"""Quality checks for the single-IDAT, unfiltered RGB PNGs from ck.capture."""
from collections import Counter
import struct
import zlib


def inspect_shot(path):
    png = path.read_bytes()
    w, h = struct.unpack_from('>II', png, 16)
    if png[37:41] != b'IDAT' or png[24:26] != b'\x08\x02':
        raise ValueError('expected CK capture PNG')
    pixels = zlib.decompress(png[41:])
    stride = 3 * w + 1
    if len(pixels) != stride * h or any(pixels[::stride]):
        raise ValueError('unexpected CK scanlines')

    def sample(x, y):
        i = y * stride + 1 + 3 * x
        return sum(pixels[i:i+3]) // 3

    background = Counter(sample(x, y) for x in range(8, w, 16)
                         for y in range(8, h, 16)).most_common(1)[0][0]
    # Adjacent references can enter the sides of a wide viewport. Split only
    # across broad empty gutters, never across the selected pivot.
    columns = [x for x in range(6, w - 4, 4)
               if any(abs(sample(x, y) - background) > 20 for y in range(6, h - 4, 4))]
    left, right = 0, w
    for a, b in zip(columns, columns[1:]):
        if b - a > w * .12:
            if b < w // 2:
                left = (a + b) // 2
            elif a > w // 2:
                right = (a + b) // 2
                break
    levels, xs, ys = [], set(), set()
    for y in range(6, h - 4, 4):
        for x in columns:
            if not left <= x < right:
                continue
            value = sample(x, y)
            if abs(value - background) < 12:
                continue
            if min(x, y, w - x, h - y) <= 8 and abs(value - background) > 30:
                return 'cropped'
            levels.append(value)
            xs.add(x)
            ys.add(y)
    if len(levels) < 100:
        return 'empty'
    levels.sort()
    if levels[-len(levels)//10] - levels[len(levels)//10] < 12:
        return 'unlit or flat'
    from .ck.capture import png_bytes
    pad = max(16, (max(ys) - min(ys)) // 10)
    x0, x1 = max(left, min(xs) - pad), min(right, max(xs) + pad)
    y0, y1 = max(0, min(ys) - pad), min(h, max(ys) + pad)
    bgra = bytearray()
    for y in range(y0, y1):
        start = y * stride + 1
        row = pixels[start + 3*x0:start + 3*x1]
        line = bytearray(4 * (x1 - x0))
        line[0::4], line[1::4], line[2::4] = row[2::3], row[1::3], row[0::3]
        bgra.extend(line)
    path.write_bytes(png_bytes(x1 - x0, y1 - y0, bgra))
    return None
