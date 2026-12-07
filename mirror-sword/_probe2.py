from PIL import Image
import numpy as np
import sys

p = sys.argv[1] if len(sys.argv) > 1 else r'mirror-sword\shot.png'
a = np.asarray(Image.open(p).convert('RGB'), dtype=float)
lum = a.mean(axis=2)
H, W = lum.shape

def probe(name, x, y, r=14):
    x=int(round(x)); y=int(round(y))
    blk = lum[max(0,y-r):min(H,y+r+1), max(0,x-r):min(W,x+r+1)]
    print('%-28s @(%d,%d): min %.0f med %.0f max %.0f' % (name, x, y, blk.min(), np.median(blk), blk.max()))

# Expected card centers
root_c   = (CX if False else 800 - 45, 113 - 38)   # left edge 800, w~90 -> center x 755; top 113-38=75
# root card: left=CX=800, top=BTOP-0.062*H=175-62=113; translate(-50%,-160%) -> center at (800-45, 113-38)
probe('root card center', 755, 75)
# p1: left=800-0.27*800=584, y=BTOP+0.10*760=251; translate(-50%,-50%) -> center (539, 211)
probe('p1 center', 539, 211)
# c1: x=800-0.44*800=448, y=175+0.29*760=395 -> center (403, 279)
probe('c1 center', 403, 279)
# c2: x=800-0.15*800=688, y=175+0.47*760=532 -> center 643..493.. let's compute: 688-45=643 right 733; top 494 bottom 518 -> center (643, 494)
probe('c2 center', 643, 494)
# trunk line x=800 vertical
probe('trunk mid', 800, 200)
probe('trunk bottom', 800, 500)
# svg tree element itself - check root area anywhere near
probe('above root', 800, 60)
probe('below p1', 800, 280)
# sky sample
probe('sky corner', 100, 100)
