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

    def test_idle_footer_is_quiet_and_real_notices_remain(self):
        root, ui = self.make_ui()
        ui.queue_view([], [], False, False, False)
        self.assertEqual(ui.status_text.cget("text"), "")
        ui.notice.set("Unable to read source")
        ui.queue_view([], [], False, False, False)
        self.assertEqual(ui.status_text.cget("text"), "Unable to read source")
        ui.notice.set("")
        ui.preview_pending = True
        ui.queue_view([], [], False, False, False)
        self.assertTrue(ui.status_text.cget("text").startswith("Reading video"))
        ui.preview_pending = False
        ui.queue_view([], [], True, False, False)
        self.assertEqual(ui.status_text.cget("text"), "Rendering")
        ui.queue_view([], [], True, False, False, queue_paused=True)
        self.assertEqual(ui.status_text.cget("text"), "Queue paused")
    def test_inline_progress_and_cancel_controls(self):
        root, ui = self.make_ui()
        calls=[]
        ui.inline_render_cancel.configure(command=lambda: calls.append("cancel"))
        self.assertFalse(ui.inline_render_panel.winfo_manager())
        for width,height in ((1210,790),(850,580),(980,720)):
            ui.root.place(x=0,y=0,width=width,height=height)
            ui.resize_view(SimpleNamespace(widget=ui.root,width=width,height=height))
            ui.show_workspace("Interpolation")
            ui.show_inline_render("Interpolating · 42%", "64/192 frames · 20 FPS · Elapsed 00:04 · ETA 00:06",42)
            root.update_idletasks()
            self.assertEqual(ui.inline_render_bar["value"],42)
            self.assertTrue(ui.inline_render_panel.winfo_manager())
            self.assertGreaterEqual(ui.inline_render_panel.winfo_y(),
                                    ui.output_dashboard.winfo_y()+ui.output_dashboard.winfo_height())
            self.assertTrue(ui.inline_render_cancel.instate(["!disabled"]))
            self.assertGreaterEqual(ui.inline_render_cancel.winfo_width(),ui.inline_render_cancel.winfo_reqwidth())
            self.assertGreater(ui.viewport.winfo_height(),100)
            ui.inline_render_cancel.invoke()
            self.assertTrue(calls)
            ui.show_inline_render("Cancelling...", "Stopping tools",42,cancelling=True)
            self.assertTrue(ui.inline_render_cancel.instate(["disabled"]))
            ui.show_inline_render()
            self.assertFalse(ui.inline_render_panel.winfo_manager())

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

    def test_cadence_is_opt_in_and_retains_choice(self):
        root, ui = self.make_ui()
        self.assertTrue(ui.cadence_toggle.instate(["disabled", "!selected"]))
        ui.set_cadence_available(True)
        self.assertTrue(ui.cadence_toggle.instate(["!disabled", "!selected"]))
        ui.cadence.set(True)
        ui.set_cadence_available(False)
        self.assertTrue(ui.cadence_toggle.instate(["disabled", "!selected"]))
        ui.set_cadence_available(True)
        self.assertTrue(ui.cadence_toggle.instate(["!disabled", "selected"]))

    def test_anti_warp_retains_choice_across_ineligible_settings(self):
        root, ui = self.make_ui()
        toggle = ui.anti_warp_toggle
        ui.set_anti_warp_available(True)
        self.assertTrue(toggle.instate(["!disabled", "selected"]))
        ui.set_anti_warp_available(False)
        self.assertTrue(toggle.instate(["disabled", "!selected"]))
        self.assertIn("unavailable", toggle.cget("text"))
        ui.set_anti_warp_available(True)
        self.assertTrue(toggle.instate(["selected"]))
        toggle.invoke()
        ui.set_anti_warp_available(False)
        ui.set_anti_warp_available(True)
        self.assertTrue(toggle.instate(["!disabled", "!selected"]))

    def test_tabs_and_render_controls_across_window_sizes(self):
        root, ui = self.make_ui()
        self.assertEqual(list(ui.tabs), ["Interpolation", "Render queue", "Encoding", "Settings", "Diagnostics"])
        ui.rate_note.configure(text="Matches source colors with lossless encoding.")
        ui.message.configure(text="Export complete")
        for width, height in ((1210, 790), (850, 580), (1210, 663), (980, 720)):
            with self.subTest(width=width, height=height):
                ui.root.place(x=0, y=0, width=width, height=height)
                ui.resize_view(SimpleNamespace(widget=ui.root, width=width, height=height))
                ui.show_workspace("Interpolation")
                ui.queue_view([], [], False, False, False)
                root.update_idletasks()
                idle = ui.viewport.winfo_height()
                for widget in (*ui.toggles.winfo_children(), ui.go, ui.anti_warp_toggle.master, ui.anti_warp_toggle):
                    self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth(), str(widget))
                self.assertLessEqual(ui.go.winfo_y() + ui.go.winfo_height(), ui.dashboard_action.winfo_height())
                self.assertGreater(idle, 150)
                ui.show_workspace("Render queue")
                root.update_idletasks()
                self.assertTrue(ui.filter_empty.winfo_manager())
                self.assertTrue(ui.queue_filter.winfo_manager())
                ui.filter.set("All jobs")
                ui.queue_view([1], [1], True, False, False, can_stop_queue=False)
                root.update_idletasks()
                self.assertTrue(ui.queue_panel.winfo_manager())
                self.assertFalse(ui.cancel_queue_button.winfo_manager())
                ui.queue_view([1, 2], [1, 2], True, False, True)
                root.update_idletasks()
                self.assertTrue(ui.tree.winfo_manager())
                for widget in (ui.cancel_queue_button, ui.cancel_button):
                    self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())
                ui.queue_view([1], [], False, False, False)
                root.update_idletasks()
                self.assertTrue(ui.filter_empty.winfo_manager())
                self.assertGreater(ui.queue_panel.winfo_height(), 200)
                ui.show_workspace("Encoding")
                root.update_idletasks()
                for widget in (ui.quality, ui.audio_toggle, ui.dest, ui.open_folder):
                    self.assertGreaterEqual(widget.winfo_width(), widget.winfo_reqwidth())
                    self.assertLessEqual(widget.winfo_rooty() + widget.winfo_height(),
                                        ui.root.winfo_rooty() + height)
                ui.show_workspace("Settings")
                root.update_idletasks()
                self.assertGreaterEqual(ui.gpu_box.winfo_width(), ui.gpu_box.winfo_reqwidth())
                self.assertLessEqual(ui.gpu_box.winfo_rooty() + ui.gpu_box.winfo_height(),
                                    ui.root.winfo_rooty() + height)

    def test_theme_persistence_live_palette_and_invalid_config(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import studio
        root, ui = self.make_ui()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "appearance.json"
            with patch("studio.appearance_path", return_value=path):
                path.write_text('{"theme": [], "accent": "bad"}')
                self.assertEqual(studio.read_appearance(), studio._APPEARANCE_DEFAULT)
                ui.theme_choice.set("Paper")
                ui.choose_accent("#0720a0")
                ui.apply_appearance()
                self.assertEqual(ui.appearance, {"theme":"Paper","accent":"#0720a0"})
                self.assertEqual(studio.read_appearance(), ui.appearance)
                self.assertEqual(ui.root.cget("bg"), studio.palette_for(ui.appearance)["BG"])
                self.assertEqual(ui.rate_output.cget("fg"), studio.ACCENT)
                self.assertGreaterEqual(studio._contrast(studio.ACCENT, studio.CARD), 4.5)
                dialog = tk.Toplevel(root)
                dialog.withdraw()
                dialog.configure(bg=studio.PANEL)
                fresh = ui.label(dialog, "Dialog title")
                self.assertEqual(fresh.cget("fg"), studio.TEXT)
                self.assertGreaterEqual(studio._contrast(fresh.cget("fg"), fresh.cget("bg")), 4.5)
                dialog.destroy()
                ui.reset_appearance()
                self.assertEqual(studio.read_appearance(), studio._APPEARANCE_DEFAULT)
                self.assertEqual(ui.root.cget("bg"), studio._DEFAULT_PALETTE["BG"])

    def test_instant_theme_selection_and_full_palette_roundtrip(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import studio
        root, ui = self.make_ui()
        ui.root.place(x=0, y=0, width=850, height=580)
        root.update_idletasks()
        def all_children(widget):
            for child in widget.winfo_children():
                yield child
                yield from all_children(child)
        def theme_button(value):
            return next(w for w in all_children(ui.root) if w.winfo_class()=="TRadiobutton" and
                        w.cget("value")==value)
        before = (ui.options.cget("bg"), ui.rate_source.cget("bg"),
                  ui.cuts_toggle.master.cget("bg"), ui.rate_output.cget("fg"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "appearance.json"
            with patch("studio.appearance_path", return_value=path):
                ui.workspace.buttons["Settings"].invoke()
                self.assertEqual(ui.workspace.select(), str(ui.tabs["Settings"]))
                theme_button("Midnight").invoke()
                self.assertEqual(studio.read_appearance()["theme"],"Midnight")
                self.assertEqual(ui.options.cget("bg"), studio.PANEL)
                ui.swatch_buttons["#72bbff"].invoke()
                self.assertEqual(studio.read_appearance()["accent"], "#72bbff")
                with patch("studio.colorchooser.askcolor",return_value=((238,129,89),"#ee8159")):
                    ui.custom_color_button.invoke()
                self.assertEqual(studio.read_appearance()["accent"],"#ee8159")
                self.assertIn("#EE8159",ui.custom_color_button.cget("text"))
                theme_button("Paper").invoke()
                self.assertEqual(studio.read_appearance()["theme"],"Paper")
                self.assertEqual(ui.options.cget("bg"), studio.PANEL)
                self.assertEqual(ui.rate_source.cget("bg"), studio.PANEL)
                ui.reset_appearance()
                self.assertEqual(studio.read_appearance(), studio._APPEARANCE_DEFAULT)
                after = (ui.options.cget("bg"), ui.rate_source.cget("bg"),
                         ui.cuts_toggle.master.cget("bg"), ui.rate_output.cget("fg"))
                self.assertEqual(before, after)
                ui.workspace.cycle(-1)
                self.assertEqual(ui.workspace.select(), str(ui.tabs["Encoding"]))

    def test_output_estimates_match_render_math(self):
        from fractions import Fraction
        from desktop import ClipRate, predicted_render
        clip = ClipRate(Fraction(24),27,width=1920,height=1080)
        self.assertEqual(predicted_render([clip],[Fraction(48)],"Match source"),("1920 × 1080","54","1.125s"))
        self.assertEqual(predicted_render([clip],[Fraction(60)],"Match source"),("1920 × 1080","68","1.133s"))
        odd = ClipRate(Fraction(24),24,width=1919,height=1079)
        self.assertEqual(predicted_render([odd],[Fraction(48)],"Compatible MP4"),("1920 × 1080","48","1.000s"))
        self.assertEqual(predicted_render([clip,odd],[Fraction(48),Fraction(48)],"RGB AVI"),("Mixed sizes","102","2.125s"))
        self.assertEqual(predicted_render([],[],"Fast"),("—","—","—"))

    def test_compact_sidebar_brand_and_contextual_setup(self):
        root, ui = self.make_ui()
        ui.root.place(x=0,y=0,width=1210,height=790)
        ui.resize_view(SimpleNamespace(widget=ui.root,width=1210,height=790))
        root.update_idletasks()
        self.assertFalse(ui.header.winfo_manager())
        self.assertTrue(ui.workspace.rail_brand.winfo_manager())
        self.assertFalse(ui.ready_label.winfo_manager())
        before=ui.workspace.rail.winfo_width()
        ui.workspace.tab(ui.tabs["Render queue"], text="Render queue · 12")
        root.update_idletasks()
        self.assertEqual(ui.workspace.rail.winfo_width(),before)
        self.assertEqual(ui.workspace.nav_markers["Interpolation"].cget("bg"), __import__("studio").ACCENT)
        ui.workspace.buttons["Settings"].invoke()
        self.assertEqual(ui.workspace.select(),str(ui.tabs["Settings"]))
        parent=ui.setup_button
        while parent is not None and parent is not ui.tabs["Settings"]:
            parent=parent.master
        self.assertIs(parent,ui.tabs["Settings"])
        ui.root.place(x=0,y=0,width=850,height=580)
        ui.resize_view(SimpleNamespace(widget=ui.root,width=850,height=580))
        root.update_idletasks()
        self.assertTrue(ui.header.winfo_manager())
        self.assertFalse(ui.workspace.rail_brand.winfo_manager())
        self.assertFalse(ui.ready_label.winfo_manager())
