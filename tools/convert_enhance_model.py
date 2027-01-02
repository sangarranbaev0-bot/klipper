"""Один раз переводит официальные веса realesr-general-x4v3.pth (Real-ESRGAN, BSD-3) в формат ncnn. Без torch.
Запуск: python tools/convert_enhance_model.py realesr-general-x4v3.pth klipper/models/enhance"""
import collections, io, pickle, struct, sys, zipfile
import numpy as np


def load(path):
    z = zipfile.ZipFile(path)
    root = z.namelist()[0].split("/")[0]

    class Safe(pickle.Unpickler):  # только то, из чего состоят веса: чужой код из файла не выполнится
        def find_class(self, mod, name):
            if (mod, name) == ("collections", "OrderedDict"):
                return collections.OrderedDict
            if (mod, name) == ("torch._utils", "_rebuild_tensor_v2"):
                return lambda st, off, size, stride, *a: st[off:off + int(np.prod(size))].reshape(size)
            if (mod, name) == ("torch", "FloatStorage"):
                return np.float32
            raise pickle.UnpicklingError(f"{mod}.{name}")

        def persistent_load(self, pid):
            return np.frombuffer(z.read(f"{root}/data/{pid[2]}"), pid[1])

    d = Safe(io.BytesIO(z.read(f"{root}/data.pkl"))).load()
    return d.get("params_ema") or d.get("params") or d


def convert(w, out):
    ids = sorted({int(k.split(".")[1]) for k in w})
    convs = [i for i in ids if w[f"body.{i}.weight"].ndim == 4]
    layers = ["Input data 0 1 data", "Split split 1 2 data d0 d1"]
    blob, last, n = [], "d1", 0
    for i in ids:
        v = w[f"body.{i}.weight"]
        top, n = f"b{n}", n + 1
        if v.ndim == 4:
            layers.append(f"Convolution c{i} 1 1 {last} {top} 0={v.shape[0]} 1=3 4=1 5=1 6={v.size}")
            data = v.astype(np.float16).tobytes()
            blob += [struct.pack("<I", 0x01306B47), data, b"\0" * (-len(data) % 4), w[f"body.{i}.bias"].tobytes()]
        else:
            layers.append(f"PReLU p{i} 1 1 {last} {top} 0={v.size}")
            blob.append(v.tobytes())
        last = top
    assert w[f"body.{convs[-1]}.weight"].shape[0] == 48  # 3 цвета × 4 × 4
    layers += [f"PixelShuffle shuffle 1 1 {last} up 0=4", "Interp base 1 1 d0 big 0=1 1=4.000000e+00 2=4.000000e+00",
               "BinaryOp add 2 1 up big output"]
    blobs = sum(int(x.split()[3]) for x in layers)
    with open(f"{out}/realesr-general-x4v3.param", "w", newline="\n") as f:
        f.write(f"7767517\n{len(layers)} {blobs}\n" + "\n".join(layers) + "\n")
    with open(f"{out}/realesr-general-x4v3.bin", "wb") as f:
        f.write(b"".join(blob))


if __name__ == "__main__":
    convert(load(sys.argv[1]), sys.argv[2])
