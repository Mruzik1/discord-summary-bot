from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .digest import digest_language
from .language import language_labels


def font(size, bold=False):
    candidates = ("segoeuib.ttf", "DejaVuSans-Bold.ttf") if bold else ("segoeui.ttf", "DejaVuSans.ttf")
    for candidate in candidates:
        for path in (candidate, str(Path("C:/Windows/Fonts") / candidate)):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default(size=size)


def fit(draw, text, style, max_width):
    if draw.textlength(text, font=style) <= max_width:
        return text
    while text and draw.textlength(text + "…", font=style) > max_width:
        text = text[:-1]
    return text.rstrip() + "…"


def activity_card(summary):
    labels = language_labels(digest_language(summary))
    stats = summary["stats"]
    hours = stats["hourly_messages"]
    image = Image.new("RGB", (1000, 510), "#f5f2fb")
    draw = ImageDraw.Draw(image)
    title, heading, value, label = font(32, True), font(22, True), font(29, True), font(17)
    draw.rounded_rectangle((24, 24, 976, 486), radius=27, fill="#ffffff", outline="#e1daee", width=2)
    draw.rounded_rectangle((43, 43, 957, 145), radius=17, fill="#292043")
    name = fit(draw, "#" + summary["channel_name"], title, 850)
    draw.text((64, 59), name, font=title, fill="#ffffff")
    caption = fit(draw, f"{summary['date']}   ·   {summary.get('timezone', 'UTC')}", label, 850)
    draw.text((65, 107), caption, font=label, fill="#ddd1f5")

    metrics = (("messages", stats["message_count"]), ("participants", stats["participant_count"]),
               ("topics", len(summary["topics"])))
    for index, (key, count) in enumerate(metrics):
        x = 43 + index * 308
        draw.rounded_rectangle((x, 161, x + 298, 239), radius=12, fill="#f3edfd")
        draw.text((x + 12, 171), f"{count:,}", font=value, fill="#3c2a65")
        draw.text((x + 13, 208), fit(draw, labels[key], label, 266), font=label, fill="#584977")

    draw.text((52, 258), labels["activity"], font=heading, fill="#292043")
    left, top, baseline, span = 100, 303, 436, 840
    maximum = max(max(hours, default=0), 1)
    for y, count in ((top, maximum), (baseline, 0)):
        draw.line((left, y, left + span, y), fill="#e1daee", width=2)
        draw.text((left - 10, y), str(count), anchor="rm", font=label, fill="#584977")
    step = span / 24
    for hour, count in enumerate(hours):
        x = left + hour * step
        if count:
            height = max(3, (baseline - top) * count / maximum)
            draw.rounded_rectangle((x + 5, baseline - height, x + step - 5, baseline),
                                   radius=4, fill="#7053c7" if count == maximum else "#9a84d9")
        if hour % 4 == 0:
            draw.text((x + 4, baseline + 10), f"{hour:02}:00", font=label, fill="#584977")

    result = BytesIO()
    image.save(result, format="PNG", optimize=True)
    return result.getvalue()
