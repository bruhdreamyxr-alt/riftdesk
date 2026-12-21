"""Optional, isolated NVIDIA worker helpers. Importing this file requires only Python.

The five-stage flow computation follows hzwer/Practical-RIFE, MIT, (c) 2021
hzwer. See Practical-RIFE/LICENSE in the release for the complete notice.
"""

from hashlib import sha256
import io
import os
from pathlib import Path
import tempfile


class PairCache:
    """Keep the two source features alive, never the timestep-dependent flow."""

    def __init__(self, encode):
        self.encode = encode
        self.left = self.right = None

    def get(self, left, right):
        if self.left is not left or self.right is not right:
            first = self.second if self.right is left else self.encode(left)
            self.second = self.encode(right)
            self.left, self.right, self.first = left, right, first
        return self.first, self.second


def flow_module(torch, net, warp, scale):
    """Split the 4.26 inference graph immediately after its two shared heads."""
    class Flow(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.base = net.block0
            self.blocks = torch.nn.ModuleList(getattr(net, f"block{i}") for i in range(1, 5))

        def forward(self, a, b, fa, fb, time):
            # Keep the original arithmetic order and warp padding. Every step
            # refines the flow for this exact timestep, including at high factors.
            x = torch.cat((a, b, fa, fb, time), 1)
            flow, mask, features = self.base(x, None, scale=16 / scale)
            for i, block in enumerate(self.blocks):
                left, right = flow[:, :2], flow[:, 2:4]
                x = torch.cat((warp(a, left), warp(b, right), warp(fa, left),
                               warp(fb, right), time, mask, features), 1)
                delta, mask, features = block(x, flow, scale=(8 >> i) / scale)
                flow = flow + delta
            alpha = torch.sigmoid(mask)
            return warp(a, flow[:, :2]) * alpha + warp(b, flow[:, 2:4]) * (1 - alpha)

    return Flow().eval()


def export_onnx(torch, flow, inputs):
    """Static 2-D GridSample graph. Use the legacy exporter in the pinned Torch pack."""
    buf = io.BytesIO()
    torch.onnx.export(flow, inputs, buf, input_names=list(_INPUTS), output_names=["frame"],
                      opset_version=17, dynamo=False)
    return buf.getvalue()


_INPUTS = ("left", "right", "head_left", "head_right", "timestep")


def engine_key(checkpoint, gpu, versions, shape):
    # Increment this tag for every change to the forward graph or build flags.
    return sha256(repr(("rife426-1-fp32", checkpoint, gpu, versions, tuple(shape))).encode()).hexdigest()


class TensorRT:
    """One fixed-shape TensorRT 10 engine per render, running on Torch's stream."""

    def __init__(self, torch, flow, inputs, checkpoint, directory):
        import tensorrt as trt
        if not trt.__version__.startswith("10."):
            raise RuntimeError("The NVIDIA worker requires TensorRT 10.")
        image = inputs[0]
        gpu = torch.cuda.get_device_properties(image.device)
        versions = (trt.__version__, torch.__version__, torch.version.cuda)
        key = engine_key(checkpoint, (gpu.name, gpu.major, gpu.minor), versions, image.shape)
        path = directory / (key + ".plan")
        self.torch = torch
        self.logger = trt.Logger(trt.Logger.ERROR)
        self.runtime = trt.Runtime(self.logger)
        self.engine = None
        # Only use the local per-user cache. Never read plans from a media folder
        # or import a plan as part of an externally supplied model.
        try:
            data = path.read_bytes()
            if sha256(data[32:]).digest() == data[:32]:
                self.engine = self.runtime.deserialize_cuda_engine(data[32:])
        except (OSError, RuntimeError):
            pass
        if self.engine is None:
            print("RD_BUILD", flush=True)
            builder = trt.Builder(self.logger)
            network = builder.create_network(0)
            parser = trt.OnnxParser(network, self.logger)
            if not parser.parse(export_onnx(torch, flow, inputs)):
                raise RuntimeError("TensorRT could not parse the 4.26 graph.")
            config = builder.create_builder_config()
            config.clear_flag(trt.BuilderFlag.TF32)
            config.set_memory_pool_limit(trt.MemoryPoolType.WORKSPACE, 1 << 30)
            plan = builder.build_serialized_network(network, config)
            if plan is None:
                raise RuntimeError("TensorRT could not build the 4.26 graph.")
            data = bytes(plan)
            self.engine = self.runtime.deserialize_cuda_engine(data)
            if self.engine is None:
                raise RuntimeError("TensorRT could not load its engine.")
            try:
                directory.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=directory) as tmp:
                    staged = Path(tmp) / path.name
                    staged.write_bytes(sha256(data).digest() + data)
                    os.replace(staged, path)
            except OSError:
                pass  # A read-only/full cache does not prevent rendering.
        self.context = self.engine.create_execution_context()
        if self.context is None:
            raise RuntimeError("No TensorRT execution context.")
        self.output = torch.empty_like(image, memory_format=torch.contiguous_format)
        for name, tensor in zip((*_INPUTS, "frame"), (*inputs, self.output)):
            if (self.engine.get_tensor_dtype(name) != trt.float32
                    or tuple(self.engine.get_tensor_shape(name)) != tuple(tensor.shape)
                    or self.engine.get_tensor_format(name) != trt.TensorFormat.LINEAR):
                raise RuntimeError("Unexpected engine tensor layout.")

    def __call__(self, *inputs):
        buffers = [tensor.contiguous() for tensor in inputs]
        for name, buf in zip((*_INPUTS, "frame"), (*buffers, self.output)):
            if not self.context.set_tensor_address(name, buf.data_ptr()):
                raise RuntimeError("TensorRT binding failed.")
        stream = self.torch.cuda.current_stream(self.output.device)
        if not self.context.execute_async_v3(stream.cuda_stream):
            raise RuntimeError("TensorRT execution failed.")
        return self.output


def equivalent(torch, test, reference, exact):
    if test.shape != reference.shape or not torch.isfinite(test).all().item():
        return False
    if exact:
        return torch.equal(test, reference)
    delta = (test.float() - reference.float()).abs()
    return delta.max().item() <= 1 and delta.mean().item() <= .01


class GuardedInference:
    """Probe actual frames and disable optimization for the clip on failure."""

    def __init__(self, torch, model, warp, spec, backend, quality, checkpoint, directory, warn):
        self.torch = torch
        self.model = model
        self.warp = warp
        self.spec = spec
        self.backend = backend
        self.exact = backend != "tensorrt" or quality in {"lossless rgb", "match source", "compatible mp4", "rgb avi"}
        self.checkpoint = checkpoint
        self.directory = directory
        self.warn = warn
        self.features = self.runner = None
        self.probes = 0
        self.last_probe = None
        self.disabled = False

    def _run(self, a, b, t):
        if self.features is None:
            self.features = PairCache(self.model.flownet.encode)
        fa, fb = self.features.get(a, b)
        time = a.new_full((1, 1, *a.shape[-2:]), t)
        args = (a, b, fa, fb, time)
        if self.runner is None:
            flow = flow_module(self.torch, self.model.flownet, self.warp, self.spec["scale"])
            self.runner = (TensorRT(self.torch, flow, args, self.checkpoint, self.directory)
                           if self.backend == "tensorrt" else flow)
        return self.runner(*args)

    def _pixels(self, image):
        return image[0, :, :self.spec["h"], :self.spec["w"]].clamp(0, 1).mul(255).round()

    def __call__(self, a, b, t):
        def reference():
            return self._pixels(self.model.inference(a, b, t, self.spec["scale"]))

        if self.disabled:
            return reference()
        try:
            candidate = self._pixels(self._run(a, b, t))
            # Probe the first pair, a reused right feature, and the first
            # visibly changing pair (a static title can mask a bad graph).
            if self.probes < 3 and self.last_probe is not a:
                self.last_probe = a
                if self.probes == 2 and self.torch.equal(a, b):
                    return candidate
                expected = reference()
                if not equivalent(self.torch, candidate, expected, self.exact):
                    self._fallback("parity")
                    return expected
                self.probes += 1
                if self.probes == 3:
                    self.last_probe = None
            return candidate
        except Exception:
            self._fallback("runtime")
        return reference()

    def _fallback(self, reason):
        self.disabled = True
        self.features = self.runner = self.last_probe = None
        self.warn(reason)
