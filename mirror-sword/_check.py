from PIL import Image
import numpy as np, sys

p = sys.argv[1] if len(sys.argv) > 1 else r'mirror-sword\shot.png'
a = np.asarray(Image.open(p).convert('RGB'), dtype=float)
lum = a.mean(axis=2)
H, W = lum.shape
r, g, b = a[:, :, 0], a[:, :, 1], a[:, :, 2]

print('size %dx%d  mean %.1f  max %.0f' % (W, H, lum.mean(), lum.max()))
print('bright px >170 : %d' % int((lum > 170).sum()))
print('bright px >220 : %d' % int((lum > 220).sum()))

# 剑身中心列
cx = W // 2
col = lum[:, cx - 3:cx + 4].mean(axis=1)
print('center column: min %.0f med %.0f max %.0f' % (col.min(), np.median(col), col.max()))
print('center samples:', [int(col[int(H * f)]) for f in (0.10, 0.20, 0.35, 0.50, 0.65, 0.80, 0.92)])

# 绿色像素（剑身/叶子）
greenish = ((g > r + 12) & (g > b + 4) & (g > 90))
print('greenish px : %d' % int(greenish.sum()))
ys, xs = np.nonzero(greenish)
if len(xs):
    print('greenish bbox: x %d..%d  y %d..%d' % (xs.min(), xs.max(), ys.min(), ys.max()))

# 白卡
white = (lum > 215)
print('white-card px: %d' % int(white.sum()))
ys2, xs2 = np.nonzero(white)
if len(xs2):
    print('white bbox  : x %d..%d  y %d..%d' % (xs2.min(), xs2.max(), ys2.min(), ys2.max()))

# 左右两侧卡片
L = white[int(H * 0.15):int(H * 0.95), int(W * 0.02):int(W * 0.44)].sum()
R = white[int(H * 0.15):int(H * 0.95), int(W * 0.56):int(W * 0.98)].sum()
print('white left / right : %d / %d' % (int(L), int(R)))

# 粗略 ASCII 预览
ramp = ' .:-=+*#%@'
sm = np.asarray(Image.open(p).convert('L').resize((72, 34), Image.LANCZOS), dtype=float)
for y in range(34):
    print('%2d ' % y + ''.join(ramp[min(9, int((v / 255) * 10))] for v in sm[y]))
