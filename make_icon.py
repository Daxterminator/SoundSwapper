"""Compone l'icona di Sound Swapper: icona di R.E.P.O. + altoparlante. Uso: python make_icon.py"""
from PIL import Image, ImageDraw

S = 1024
base = Image.open("assets/repo_icon.png").convert("RGBA").resize((S, S), Image.LANCZOS)
badge = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(badge)
cx, cy, r = int(S * 0.70), int(S * 0.70), int(S * 0.30)
d.ellipse((cx - r - 14, cy - r - 14, cx + r + 14, cy + r + 14), fill=(255, 255, 255, 255))       # bordo chiaro
d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(22, 25, 29, 255))                               # fondo scuro
u = r / 100.0
white = (255, 255, 255, 255)
# altoparlante: scatola + cono
d.rectangle((cx - 58 * u, cy - 17 * u, cx - 30 * u, cy + 17 * u), fill=white)
d.polygon([(cx - 34 * u, cy - 17 * u), (cx - 2 * u, cy - 48 * u), (cx - 2 * u, cy + 48 * u), (cx - 34 * u, cy + 17 * u)], fill=white)
# onde sonore
for k, rad in enumerate((26, 44, 62)):
    box = (cx - 2 * u - rad * u + 2 * u, cy - rad * u, cx - 2 * u + rad * u + 2 * u, cy + rad * u)
    d.arc(box, -42, 42, fill=(59, 130, 246, 255), width=int(9 * u))
out = Image.alpha_composite(base, badge)
out.resize((256, 256), Image.LANCZOS).save("assets/icon.png")
out.save("assets/icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print("ok")
