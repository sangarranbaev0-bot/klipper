"""Эффекты, звуки и стикеры, которые ставят в редакторе на конкретную секунду клипа."""
import os

VIDEO = ("zoom", "shake", "flash", "bw")
SOUNDS = ("boom", "drums", "beep", "sound")     # "sound" — свой файл
STICKERS = ("wow", "haha", "arrow", "circle", "image")  # "image" — своя картинка
KINDS = VIDEO + SOUNDS + STICKERS
FILES = {"sound": (".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac"), "image": (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")}
LEN = {"zoom": 0.9, "shake": 0.6, "flash": 0.15, "bw": 1.5, "boom": 0.8, "drums": 0.8, "beep": 0.5, "sound": 3.0}
STICK = 1.5  # сколько секунд висит стикер
_SYNTH = {"boom": "sine=f=55:r=44100:d=0.8,afade=t=out:st=0.05:d=0.75,volume=4",
          "drums": "aevalsrc='sin(2*PI*120*t)*exp(-30*mod(t\\,0.13))':s=44100:d=0.8,volume=2.5",
          "beep": "sine=f=1000:r=44100:d=0.5,volume=2"}
_ASS = {"wow": "ВАУ!", "haha": "ХА-ХА"}


def clean(items):
    """Список из редактора: [{"t": секунда исходника, "k": вид, "file": путь}]. Чужие виды и типы файлов не принимаются."""
    out = []
    for it in list(items or [])[:30]:
        try:
            k, t = str(it["k"]), max(0.0, float(it["t"]))
        except (KeyError, TypeError, ValueError):
            raise ValueError("Неверно задан эффект")
        if k not in KINDS:
            raise ValueError("Неизвестный эффект: " + k)
        one = {"t": round(t, 2), "k": k}
        if k in FILES:
            path = str(it.get("file") or "").strip().strip('"')
            if not path.lower().endswith(FILES[k]) or not os.path.isfile(path):
                raise ValueError("Файл для эффекта не найден: " + path)
            one["file"] = os.path.abspath(path)
        out.append(one)
    return sorted(out, key=lambda x: x["t"])


def _on(times, length):
    return "+".join(f"between(t,{t:.2f},{t + length:.2f})" for t in times)


def video(items, size):
    """Фильтры кадра для наезда, тряски, вспышки и чёрно-белого момента (время — в готовом клипе)."""
    at = lambda k: [x["t"] for x in items if x["k"] == k]
    W, H = size
    f = ""
    if at("zoom"):
        z = "(1+0.3*(" + "+".join(f"between(t,{t:.2f},{t + LEN['zoom']:.2f})*pow(sin(PI*(t-{t:.2f})/{LEN['zoom']}),2)" for t in at("zoom")) + "))"
        f += f",scale=w='trunc({W}*{z}/2)*2':h='trunc({H}*{z}/2)*2':eval=frame:flags=bilinear,crop={W}:{H}"
    if at("shake"):
        on = _on(at("shake"), LEN["shake"])
        f += f",scale={W * 108 // 200 * 2}:{H * 108 // 200 * 2},crop={W}:{H}:x='(iw-ow)/2+30*sin(t*70)*({on})':y='(ih-oh)/2+30*cos(t*55)*({on})'"
    if at("bw"):
        f += f",hue=s=0:enable='{_on(at('bw'), LEN['bw'])}'"
    if at("flash"):
        f += f",drawbox=x=0:y=0:w=iw:h=ih:color=white@0.85:t=fill:enable='{_on(at('flash'), LEN['flash'])}'"
    return f


def ass(items, size, nick=""):
    """Субтитры с текстовыми стикерами, стрелкой, кругом и ником в углу; пустая строка, если нечего рисовать."""
    from .safe import ass_text
    from .core import _ts
    W, H = size
    r = W // 7
    draw = {"arrow": f"{{\\an5\\pos({W // 2},{int(H * .36)})\\p1\\1c&H00D4FF&\\bord6}}m 60 0 l 140 0 140 160 200 160 100 290 0 160 60 160",
            "circle": f"{{\\an5\\pos({W // 2},{H // 2})\\p1\\1a&HFF&\\3c&H00D4FF&\\bord14}}m {r} 0 b {r * 2} 0 {r * 2} {r * 2} {r} {r * 2} b 0 {r * 2} 0 0 {r} 0"}
    lines = []
    for x in items:
        k, t = x["k"], x["t"]
        if k in _ASS:
            text = f"{{\\an5\\pos({W // 2},{int(H * .3)})\\fs{W // 7}\\frz8\\fscx50\\fscy50\\t(0,180,\\fscx100\\fscy100)}}{_ASS[k]}"
        elif k in draw:
            text = draw[k]
        else:
            continue
        lines.append(f"Dialogue: 3,{_ts(t)},{_ts(t + STICK)},S,,0,0,0,,{text}")
    nick = " ".join(ass_text(nick).split())
    if nick:
        lines.append(f"Dialogue: 3,0:00:00.00,9:00:00.00,N,,0,0,0,,{nick}")
    if not lines:
        return ""
    return (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {W}\nPlayResY: {H}\n\n[V4+ Styles]\n"
            "Format: Name,Fontname,Fontsize,PrimaryColour,OutlineColour,BackColour,Bold,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding\n"
            "Style: S,Arial,120,&H0000D4FF,&H00000000,&H00000000,-1,1,8,3,5,0,0,0,1\n"
            "Style: N,Arial,36,&H00FFFFFF,&H00000000,&H64000000,-1,1,3,0,9,30,30,40,1\n\n"
            "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n" + "\n".join(lines) + "\n")


def images(items, size, first_input):
    """Свои картинки поверх кадра: (входы ffmpeg, продолжение графа видео)."""
    inputs, g = [], ""
    for n, x in enumerate((x for x in items if x["k"] == "image"), first_input):
        inputs += ["-loop", "1", "-i", x["file"]]
        g += (f"[s{n}];[{n}:v]scale={size[0] // 2}:-1,format=rgba[p{n}];"
              f"[s{n}][p{n}]overlay=(W-w)/2:H*0.22:enable='between(t,{x['t']:.2f},{x['t'] + STICK:.2f})':shortest=1")
    return inputs, g


def sounds(items, first_input):
    """Звуки: (входы ffmpeg для своих файлов, список (описание потока, задержка в мс))."""
    inputs, out, n = [], [], first_input
    for x in items:
        if x["k"] not in SOUNDS:
            continue
        ms = int(x["t"] * 1000)
        if x["k"] == "sound":
            inputs += ["-t", str(LEN["sound"]), "-i", x["file"]]
            out.append((f"[{n}:a]", ms))
            n += 1
        else:
            out.append((_SYNTH[x["k"]] + ",", ms))
    return inputs, out


def mix(graph, extra, vol=1.0):
    """Подмешивает звуки в готовый звуковой граф, который кончается меткой [aout]."""
    fmt = "aformat=sample_rates=44100:channel_layouts=stereo"
    graph = graph.replace("[aout]", "[base]")
    for i, (src, ms) in enumerate(extra):
        graph += f";{src}{fmt},adelay={ms}|{ms},volume={vol:.2f}[fx{i}]"
    n = len(extra) + 1
    return graph + ";[base]" + "".join(f"[fx{i}]" for i in range(len(extra))) + f"amix=inputs={n}:duration=first:normalize=0,alimiter=limit=0.95[aout]"
