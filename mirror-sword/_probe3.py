from PIL import Image
import numpy as np
import sys

p = sys.argv[1] if len(sys.argv) > 1 else r'mirror-sword\shot.png'
a = np.asarray(Image.open(p).convert('RGB'), dtype=float)
lum = a.mean(axis=2)
H, W = lum.shape
print('size', W, H)

def probe(name, x, y, r=10):
    x=int(round(x)); y=int(round(y))
    blk = lum[max(0,y-r):min(H,y+r+1), max(0,x-r):min(W,x+r+1)]
    print('%-26s @(%d,%d): min %.0f med %.0f max %.0f' % (name, x, y, blk.min(), np.median(blk), blk.max()))

# Root card: left=800 top=113 translate(-50%,-160%) -> center approx (755, 87)
probe('root card center', 755, 87)
# p1 card: x=800-216=584 y=175+76=251 -> center (539,213)
probe('p1 card center', 539, 213)
# p2 card: x=800+16=816 y=175+0.6*760=631 -> center (771,593)
probe('p2 card center', 771, 593)
# c4 card: x=800-336=464 y=175+0.9*760=859 -> center (419,821)
probe('c4 card center', 419, 821)
# trunk x=800
for y in [113, 200, 400, 700]:
    print('trunk x=800 y=%d lum=%.0f' % (y, lum[y, 798:803].mean()))
