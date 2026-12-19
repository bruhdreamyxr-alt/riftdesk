"""Check the real Tk geometry without showing a window or opening a video."""
from types import SimpleNamespace
import unittest

try:
    import tkinter as tk
except ImportError:
    raise unittest.SkipTest("Tk is unavailable")

from studio import Studio


class Layout(Studio):
    def noop(self, *args):
        pass

    setup = advanced = sample_video = pick_clips = open_comparison = noop
    preview_details = pick_output = open_output = submit = paint_chart = noop
    cancel_all = cancel_selected = cancel_active = cancel_import = open_result = noop
    tree_selection = schedule_redraw = noop


class StudioLayoutTest(unittest.TestCase):
    def test_queue_and_render_controls_across_window_sizes(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        root.withdraw()
        ui = Layout()
        ui.root = tk.Frame(root)
        for field in ("model", "factor", "target", "preset", "filter", "notice"):
            setattr(ui, field, tk.StringVar(root))
        ui.audio = tk.BooleanVar(root, True)
        ui.protect_cuts = tk.BooleanVar(root, True)
        ui.selected = []
        ui.preview_pending = False
        ui.build()
        ui.rate_note.configure(text="Matches source colors with lossless encoding.")
        ui.message.configure(text="Export complete")
        for width, height in ((1210, 790), (850, 580), (1210, 663), (980, 720)):
            with self.subTest(width=width, height=height):
                ui.root.place(x=0, y=0, width=width, height=height)
                ui.resize_view(SimpleNamespace(widget=ui.root, width=width, height=height))
                ui.queue_view([], [], False, False, False)
                root.update_idletasks()
                idle = ui.viewport.winfo_height()
                self.assertTrue(ui.queue_empty.winfo_manager())
                self.assertFalse(ui.queue_filter.winfo_manager())
                self.assertTrue(ui.toggles.winfo_manager())
                for widget in (*ui.toggles.winfo_children(), ui.queue_empty, ui.go):
                    self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())
                self.assertLessEqual(ui.go.winfo_y() + ui.go.winfo_height(), ui.options.winfo_height())

                ui.queue_view([1], [1], True, False, True)
                root.update_idletasks()
                self.assertTrue(ui.tree.winfo_manager())
                for widget in (ui.cancel_queue_button, ui.cancel_button):
                    self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())

                ui.queue_view([1], [], False, False, False)
                root.update_idletasks()
                self.assertTrue(ui.queue_filter.winfo_manager())
                self.assertTrue(ui.filter_empty.winfo_manager())
                self.assertGreater(idle, ui.viewport.winfo_height())
