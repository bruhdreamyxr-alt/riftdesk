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
    def make_ui(self):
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
        return root, ui

    def test_live_preview_retains_old_image_until_in_place_swap(self):
        root, ui = self.make_ui()
        ui.root.place(x=0, y=0, width=1050, height=700)
        root.update_idletasks()
        ui.live_frame = tk.PhotoImage(master=root, width=16, height=9), "clip", 1, 120
        ui.draw_stage()
        items = ui.live_items
        old_name = ui.viewport.itemcget(items[0], "image")
        ui.live_frame = tk.PhotoImage(master=root, width=32, height=18), "clip", 22, 120
        # A Tk event loop pass occurs between receiving a sample and painting it.
        root.update_idletasks()
        self.assertIn(old_name, root.image_names())
        ui.draw_stage()
        self.assertEqual(ui.viewport.find_all(), items)
        self.assertEqual(ui.viewport.itemcget(items[0], "image"), str(ui.live_frame[0]))
        self.assertIn("22 / 120", ui.viewport.itemcget(items[2], "text"))
        self.assertNotIn(old_name, root.image_names())
        ui.live_frame = None
        ui.draw_stage()
        self.assertIsNone(ui.displayed_live_image)
        self.assertIsNone(ui.live_items)

    def test_anti_warp_retains_choice_across_ineligible_settings(self):
        root, ui = self.make_ui()
        toggle = ui.anti_warp_toggle
        ui.set_anti_warp_available(True)
        self.assertTrue(toggle.instate(["!disabled", "selected"]))
        ui.set_anti_warp_available(False)
        self.assertTrue(toggle.instate(["disabled", "!selected"]))
        self.assertIn("4.26 Vulkan 2×", toggle.cget("text"))
        ui.set_anti_warp_available(True)
        self.assertTrue(toggle.instate(["selected"]))
        toggle.invoke()
        ui.set_anti_warp_available(False)
        ui.set_anti_warp_available(True)
        self.assertTrue(toggle.instate(["!disabled", "!selected"]))

    def test_queue_and_render_controls_across_window_sizes(self):
        root, ui = self.make_ui()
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
                for widget in (*ui.toggles.winfo_children(), ui.queue_empty, ui.go,
                               ui.anti_warp_toggle.master, ui.anti_warp_toggle):
                    self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())
                self.assertLessEqual(ui.go.winfo_y() + ui.go.winfo_height(), ui.options.winfo_height())

                ui.filter.set("All jobs")
                ui.queue_view([1], [1], True, False, False, can_stop_queue=False)
                root.update_idletasks()
                self.assertFalse(ui.queue_panel.winfo_manager())
                self.assertFalse(ui.cancel_queue_button.winfo_manager())
                ui.queue_view([1, 2], [1, 2], True, False, True)
                root.update_idletasks()
                self.assertTrue(ui.queue_panel.winfo_manager())
                self.assertTrue(ui.tree.winfo_manager())
                for widget in (ui.cancel_queue_button, ui.cancel_button):
                    self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())

                ui.queue_view([1], [], False, False, False)
                root.update_idletasks()
                self.assertTrue(ui.queue_filter.winfo_manager())
                self.assertTrue(ui.filter_empty.winfo_manager())
                self.assertGreater(idle, ui.viewport.winfo_height())
