"""Regression checks independent of PyTorch, CUDA, and NVIDIA hardware."""
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import latest
from nvidia_rife import GuardedInference, PairCache, TensorRT, engine_key, equivalent


class NvidiaTests(unittest.TestCase):
    def test_heads_only_computed_once_across_pairs_and_timesteps(self):
        calls = []
        cache = PairCache(lambda frame: calls.append(frame) or object())
        a, b, c = object(), object(), object()
        first = cache.get(a, b)
        self.assertEqual(cache.get(a, b), first)
        self.assertEqual(cache.get(a, b), first)
        next_pair = cache.get(b, c)
        self.assertIs(first[1], next_pair[0])
        self.assertEqual(calls, [a, b, c])
        # A discontinuous seek cannot use the previous right frame.
        cache.get(a, b)
        self.assertEqual(calls, [a, b, c, a, b])

    def test_cache_key_covers_platform_model_and_shape(self):
        key = engine_key("sha", "gpu", "ver", [128, 256])
        self.assertEqual(key, engine_key("sha", "gpu", "ver", (128, 256)))
        self.assertEqual(5, len({key, engine_key("x", "gpu", "ver", [128, 256]),
                                engine_key("sha", "x", "ver", [128, 256]),
                                engine_key("sha", "gpu", "x", [128, 256]),
                                engine_key("sha", "gpu", "ver", [256, 128])}))

    def test_tensorrt_fp32_bindings_and_corrupt_cache_recovery(self):
        trt, torch = MagicMock(), MagicMock()
        trt.__version__ = "10.14.1"
        torch.__version__ = "2.9.1"
        tensor = MagicMock(shape=(1, 3, 128, 256))
        inputs = (tensor,) * 5
        torch.empty_like.return_value = tensor
        builder = trt.Builder.return_value
        builder.build_serialized_network.return_value = b"engine"
        engine = trt.Runtime.return_value.deserialize_cuda_engine.return_value
        engine.get_tensor_shape.return_value = tensor.shape
        engine.get_tensor_dtype.return_value = trt.float32
        engine.get_tensor_format.return_value = trt.TensorFormat.LINEAR
        with tempfile.TemporaryDirectory() as tmp, patch.dict("sys.modules", {"tensorrt": trt}), \
                patch("nvidia_rife.export_onnx", return_value=b"graph") as export, \
                patch("builtins.print"):
            args = torch, object(), inputs, "sha", Path(tmp)
            runner = TensorRT(*args)
            self.assertIs(runner(*inputs), tensor)
            context = engine.create_execution_context.return_value
            self.assertEqual(context.set_tensor_address.call_count, 6)
            context.execute_async_v3.assert_called_once_with(torch.cuda.current_stream.return_value.cuda_stream)
            builder.create_builder_config.return_value.clear_flag.assert_called_once_with(trt.BuilderFlag.TF32)
            TensorRT(*args)
            self.assertEqual(export.call_count, 1)
            next(Path(tmp).glob("*.plan")).write_bytes(b"invalid")
            TensorRT(*args)
            self.assertEqual(export.call_count, 2)

    def test_fails_closed_on_probe_error_or_disagreement(self):
        for failure, reason in [(RuntimeError("engine unavailable"), "runtime"), (None, "parity")]:
            with self.subTest(reason=reason):
                notices = []
                torch, model = MagicMock(), MagicMock()
                torch.equal.return_value = False
                expected = MagicMock(shape=(3, 64, 64))
                model.inference.return_value = expected
                guard = GuardedInference(torch, model, None, {"scale": 1}, "tensorrt",
                                         "lossless rgb", "", Path("."), notices.append)
                guard._pixels = lambda x: x
                guard._run = MagicMock(side_effect=failure, return_value=MagicMock(shape=expected.shape))
                self.assertIs(guard("a", "b", .25), expected)
                self.assertIs(guard("a", "b", .5), expected)
                self.assertEqual(notices, [reason])
                self.assertEqual(guard._run.call_count, 1)
                self.assertEqual(model.inference.call_count, 2)

    def test_exact_and_compressed_thresholds(self):
        torch, a, b = MagicMock(), MagicMock(), MagicMock()
        b.shape = a.shape
        torch.equal.return_value = False
        error = (a.float() - b.float()).abs()
        error.max.return_value.item.return_value = 1
        error.mean.return_value.item.return_value = .005
        self.assertFalse(equivalent(torch, a, b, exact=True))
        self.assertTrue(equivalent(torch, a, b, exact=False))
        error.max.return_value.item.return_value = 2
        self.assertFalse(equivalent(torch, a, b, exact=False))
        error.max.return_value.item.return_value = 1
        error.mean.return_value.item.return_value = .02
        self.assertFalse(equivalent(torch, a, b, exact=False))
        torch.isfinite.return_value.all.return_value.item.return_value = False
        torch.equal.return_value = True
        self.assertFalse(equivalent(torch, a, b, exact=True))

    def test_trt_optional_packages_do_not_change_cuda_availability(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "standalone.json").touch()
            root = base / "Practical-RIFE"
            with patch.object(latest, "trt_packages", return_value=base), \
                    patch.object(latest, "unavailable_reason", return_value=""):
                self.assertIn("TensorRT", latest.tensorrt_unavailable_reason(root))
                for name in ("tensorrt", "onnx"):
                    (base / name).mkdir()
                    (base / name / "__init__.py").touch()
                self.assertEqual(latest.tensorrt_unavailable_reason(root), "")
            with patch.object(latest, "unavailable_reason", return_value="missing CUDA"):
                self.assertEqual(latest.tensorrt_unavailable_reason(root), "missing CUDA")

    def test_worker_backend_and_notice(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(latest, "tensorrt_unavailable_reason", return_value=""), \
                patch.object(latest.subprocess, "Popen") as spawn:
            base = Path(tmp)
            dest = base / "out"
            latest._path(base, 1).write_bytes(b"input")

            def fake_worker(*args, **kwargs):
                for i in range(1, 5):
                    latest._path(dest, i).write_bytes(b"x" * 40)
                proc = MagicMock(returncode=0, stdout=io.BytesIO(b"RD_BUILD\nRD_FALLBACK parity\nRD_FRAME 4\n"))
                proc.poll.return_value = 0
                return proc

            spawn.side_effect = fake_worker
            notices = []
            count = latest.interpolate_latest(base, base, dest, 2, 2, 0, lambda *a: None, lambda: False,
                                              backend="tensorrt", quality="lossless rgb", on_warning=notices.append)
            self.assertEqual(count, 4)
            self.assertEqual(spawn.call_args.args[0][-2:], ["lossless rgb", "tensorrt"])
            self.assertIn("pixel check", notices[0])

    def test_isolated_worker_module_load_and_invalid_backend(self):
        self.assertTrue(callable(latest._nvidia_module().GuardedInference))
        with self.assertRaises(ValueError):
            latest.interpolate_latest(None, None, None, 3, 2, 0, None, lambda: False, backend="other")


if __name__ == "__main__":
    unittest.main()
