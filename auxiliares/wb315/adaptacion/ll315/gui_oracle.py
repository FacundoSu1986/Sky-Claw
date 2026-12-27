"""Oráculo de diálogo v315 instrumentado, GPL-3.0-or-later.

Usa controles wx reales y PatchExecute auténtico. Sustituye sólo el host de
refresh, la presentación del readme y errores; no es smoke del launcher stock.
"""

import json


def build_gui(patch, sources, root):
    import wx
    from bash import balt, bass, bolt, basher
    from bash.basher import patcher_dialog
    from bash.gui import WindowFrame

    input_tags = {
        str(k): sorted(v & {"Relev", "Delev"})
        for k, v in patch.all_tags.items()
        if v & {"Relev", "Delev"}
    }
    app = wx.App(False)
    basher.InitSettings()
    bass.settings["bash.temp_dir"] = str(root / "temp/wb")
    balt.load_app_icons()
    basher.InitImages()

    class Host(WindowFrame):
        def bind_refresh(self, bind=True):
            return False

    host = Host(
        None,
        title="WB315 isolated parity oracle",
        sizes_dict=bass.settings,
        icon_bundle=balt.Resources.bashBlue,
    )
    balt.Link.Frame = host
    tagged = {bolt.FName(k): set(v) for k, v in sources.items() if v}
    config = {
        p._config_key: {"isEnabled": False} for p in patcher_dialog.all_gui_patchers
    }
    config["ListsMerger"] = {
        "isEnabled": True,
        "autoIsChecked": False,
        "remove_empty_sublists": False,
        "configItems": list(tagged),
        "configChecks": {k: True for k in tagged},
        "configChoices": tagged,
    }

    def fail(*args, **kwargs):
        raise RuntimeError(f"GUI oracle error: {args}")

    patcher_dialog.showError = fail
    patcher_dialog.askYes = fail
    balt.playSound = lambda *args, **kwargs: None
    balt.show_log = lambda *args, **kwargs: None
    evidence = {
        "input_tags": input_tags,
        "dialog_visible": False,
        "build_method": "PatchDialog.PatchExecute",
        "scope": "instrumented dialog; not stock launcher smoke",
    }
    errors = []
    built = []
    with patcher_dialog.PatchDialog(
        host, patch, built, config, bolt.RefrData()
    ) as dialog:
        enabled = [p._config_key for p in dialog._gui_patchers if p.isEnabled]
        if enabled != ["ListsMerger"]:
            raise ValueError(f"GUI patcher drift: {enabled}")
        evidence["enabled"] = enabled
        evidence["family"] = [p._config_key for p in dialog._gui_patchers]
        actual = {}
        for p in dialog._gui_patchers:
            p.saveConfig(actual)
        evidence["tags"] = {
            str(k): sorted(v) for k, v in actual["ListsMerger"]["configChoices"].items()
        }
        if evidence["tags"] != {str(k): sorted(v) for k, v in tagged.items()}:
            raise ValueError("GUI cambió los tags explícitos")

        def click_build():
            try:
                evidence["dialog_visible"] = dialog._native_widget.IsShown()
                widget = dialog.gExecute._native_widget
                event = wx.CommandEvent(wx.EVT_BUTTON.typeId, widget.GetId())
                widget.GetEventHandler().ProcessEvent(event)
            except Exception as exc:
                errors.append(exc)
                if dialog._native_widget.IsModal():
                    dialog.cancel_modal()

        wx.CallAfter(click_build)
        dialog.show_modal()
    host.native_destroy()
    app.Destroy()
    if errors:
        raise errors[0]
    if list(map(str, built)) != ["Bashed Patch, 0.esp"]:
        raise ValueError(f"la GUI no confirmó el build: {built}")
    (root / "gui-evidence.json").write_text(
        json.dumps(evidence, indent=2), encoding="utf-8"
    )
    return evidence
