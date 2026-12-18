"""Optional CPU graph test. Run with the CUDA pack, onnx and onnxruntime installed."""
import argparse
import os
from pathlib import Path
import sys


def check(checkout):
    os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
    os.environ["TORCH_FORCE_WEIGHTS_ONLY_LOAD"] = "1"
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import latest
    if latest._digest(checkout / "train_log" / "flownet.pkl", 0, 0, latest._SIZE) != latest._SHA256:
        raise ValueError("Use the pinned Practical-RIFE 4.26 checkpoint.")
    import torch
    import onnx
    import onnxruntime
    sys.path.insert(0, str(checkout))
    from train_log.RIFE_HDv3 import Model
    from model.warplayer import warp, backwarp_tenGrid
    from nvidia_rife import GuardedInference, flow_module, export_onnx

    torch.manual_seed(9)
    torch.set_num_threads(2)
    model = Model()
    model.load_model(str(checkout / "train_log"), -1)
    model.eval()

    def source(height):
        raw = torch.randint(256, (height - 13, 249, 3), dtype=torch.uint8)
        tensor = raw.permute(2, 0, 1).unsqueeze(0).float().mul_(1 / 255)
        return torch.nn.functional.pad(tensor, (0, 7, 0, 13))

    with torch.inference_mode():
        for scale, height in [(1.0, 128), (.5, 256)]:
            a, b, c = [source(height) for _ in range(3)]
            spec = {"h": height - 13, "w": 249, "scale": scale}
            notices = []
            guard = GuardedInference(torch, model, warp, spec, "cuda", "lossless rgb",
                                     latest._SHA256, None, notices.append)
            for left, right in [(a, b), (b, c), (c, a), (a, c)]:
                for t in (1 / 3, .5, 2 / 3):
                    actual = guard(left, right, t)
                    ref = guard._pixels(model.inference(left, right, t, scale))
                    torch.testing.assert_close(actual, ref, rtol=0, atol=0)
            if notices:
                raise RuntimeError(f"Unexpected fallback {notices}")
            if scale == 1.0:
                head = model.flownet.encode
                args = (a, b, head(a), head(b), a.new_full((1, 1, height, 256), .5))
                flow = flow_module(torch, model.flownet, warp, scale)
                backwarp_tenGrid.clear()
                graph = export_onnx(torch, flow, args)
                onnx.checker.check_model(graph)
                session = onnxruntime.InferenceSession(graph, providers=["CPUExecutionProvider"])
                inputs = {k.name: v.numpy() for k, v in zip(session.get_inputs(), args)}
                output = torch.from_numpy(session.run(None, inputs)[0])
                ref = flow(*args)
                if output.shape != ref.shape or not torch.isfinite(output).all():
                    raise RuntimeError("Invalid ONNX output.")
                print("ONNX CPU max absolute RGB difference", (output - ref).abs().max().item())
        print("24 cached predictions matched original rounded RGB.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("checkout", type=Path, help="Trusted Practical-RIFE checkout")
    check(parser.parse_args().checkout.resolve())
