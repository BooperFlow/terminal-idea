"""Draw the Terminal IDEA icon (same design as terminal-idea.svg) into build/terminal-idea.ico with Pillow."""
import os
from PIL import Image, ImageDraw, ImageFont

S = 256
img = Image.new('RGBA', (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((12, 12, 244, 244), radius=36, fill=(43, 43, 43))
d.rounded_rectangle((12, 12, 244, 52), radius=36, fill=(78, 82, 84))
d.rectangle((12, 36, 244, 52), fill=(78, 82, 84))
for cx, col in ((44, (224, 108, 117)), (70, (229, 192, 123)), (96, (95, 183, 96))):
    d.ellipse((cx - 8, 24, cx + 8, 40), fill=col)
d.line([(52, 92), (100, 128), (52, 164)], fill=(204, 120, 50), width=18, joint='curve')
d.rounded_rectangle((112, 170, 176, 186), radius=6, fill=(169, 183, 198))
try:
    font = ImageFont.truetype('arialbd.ttf', 80)
except OSError:
    font = ImageFont.load_default()
d.text((148, 76), 'J', fill=(104, 151, 187), font=font)
os.makedirs('build', exist_ok=True)
img.save('build/terminal-idea.ico', sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print('build/terminal-idea.ico')
