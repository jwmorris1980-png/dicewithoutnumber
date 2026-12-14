"""Compose the channel map and its token key into one short Discord attachment."""
import io
from PIL import Image, ImageDraw, ImageFont


def compact_map(rendered, combatants):
    height = 352
    board = Image.open(rendered).convert('RGB')
    board.thumbnail((height, height), Image.Resampling.LANCZOS)
    image = Image.new('RGB', (524, height), '#22252c')
    image.paste(board, (172, 0))
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.truetype('arial.ttf', 15)
    except OSError:
        font = ImageFont.load_default()
    draw.text((14, 9), 'TOKENS', fill='#c5cbd6', font=font)
    placed = [t for t in combatants if t.get('x') is not None and t.get('y') is not None]
    if not placed:
        draw.text((14, 45), 'No tokens on the grid', fill='white', font=font)
    limit = 13 if len(placed) <= 13 else 12
    for i, token in enumerate(placed[:limit]):
        y = 39 + 23*i
        color = '#dc3158' if token.get('is_enemy') else '#69a6ff'
        draw.ellipse((14,y+4,24,y+14), fill=color)
        name = str(token['name'])
        while name and draw.textlength(name, font=font) > 92:
            name = name[:-1]
        if name != token['name']:
            name += '…'
        draw.text((33,y),name,fill='white',font=font)
        cell = f"{chr(65+token['x'])}{token['y']+1}"
        draw.text((136,y),cell,fill='#c5cbd6',font=font)
    if len(placed) > limit:
        draw.text((14,320),f'+{len(placed)-limit} more on the grid',fill='#c5cbd6',font=font)
    stream = io.BytesIO()
    image.save(stream, 'PNG')
    stream.seek(0)
    return stream
