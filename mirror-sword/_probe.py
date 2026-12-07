from PIL import Image
import numpy as np
import sys

p = sys.argv[1] if len(sys.argv) > 1 else r'mirror-sword\shot.png'
a = np.asarray(Image.open(p).convert('RGB'), dtype=float)
lum = a.mean(axis=2)
H, W = lum.shape
print('size', W, H)

def probe(name, x, y, r=12):
    x=int(x); y=int(y)
    blk = lum[max(0,y-r):min(H,y+r+1), max(0,x-r):min(W,x+r+1)]
    print('%s @(%d,%d): min %.0f med %.0f max %.0f' % (name, x, y, blk.min(), np.median(blk), blk.max()))

probe('root card area', 800, 113)
probe('p1 card area', 584, 249)
probe('c1 card area', 448, 395)
probe('c2 card area', 728, 533)
probe('p2 card area', 816, 553)
probe('tip card area', 648, 841)
# center line vertical
print('--- center column x=800 ----')
for y in [113, 249, 395, 533, 553, 753, 841]:
    print('  y=%d lum=%.0f' % (y, lum[y, 798:803].mean()))
