"""UI languages of the RX 7000 Sweet-Spot Tuner (v3.5.15, texts updated v3.5.16). English is the source text; translations live in
i18n_<code>.py as {english: translation}. Missing entries fall back to English. The technical log stays English
(it is what people paste when they ask for help).

The language is chosen in the app (globe button in the header) and stored in ui_settings.json next to the program;
on the first start the Windows display language is used if it is supported."""
import json
import locale
import os
import sys

# The 10 most used languages – Russian deliberately replaced by Ukrainian (owner's decision).
LANGS = [("en", "English"), ("de", "Deutsch"), ("es", "Español"), ("fr", "Français"), ("pt", "Português"),
         ("uk", "Українська"), ("zh", "中文 (简体)"), ("ja", "日本語"), ("hi", "हिन्दी"), ("ar", "العربية")]
CODES = [c for c, _n in LANGS]

_BASE = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
SETTINGS = os.path.join(_BASE, "ui_settings.json")
_T = {}
LANG = "en"


def _system_lang():
    try:
        if os.name == "nt":
            import ctypes
            lcid = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            name = locale.windows_locale.get(lcid, "")
        else:
            name = (locale.getlocale()[0] or os.environ.get("LANG", ""))
        code = (name or "en").split("_")[0].split("-")[0].lower()
        return code if code in CODES else "en"
    except Exception:
        return "en"


def saved_lang():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            v = json.load(f).get("lang")
        return v if v in CODES else None
    except Exception:
        return None


def save_lang(code):
    data = {}
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        pass
    data["lang"] = code
    with open(SETTINGS, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)


def saved_theme():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            v = json.load(f).get("theme")
        return v if v in ("dark", "light") else "dark"
    except Exception:
        return "dark"


def save_theme(theme):
    if theme not in ("dark", "light"):
        return
    data = {}
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        pass
    data["theme"] = theme
    with open(SETTINGS, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)


def saved_gpu():
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            v = json.load(f).get("gpu_id")
        return v if v is not None and str(v).strip() != "" else None
    except Exception:
        return None


def save_gpu(gpu_id):
    data = {}
    try:
        with open(SETTINGS, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        pass
    if gpu_id is None:
        data.pop("gpu_id", None)
    else:
        data["gpu_id"] = gpu_id
    with open(SETTINGS, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)


def load(code):
    global LANG, _T
    LANG = code if code in CODES else "en"
    _T = {}
    if LANG != "en":
        try:
            _T = dict(_module(LANG).T)
        except Exception:
            _T = {}
    return LANG


def _module(code):
    # explicit imports so PyInstaller bundles every language
    if code == "de":
        import i18n_de as m
    elif code == "es":
        import i18n_es as m
    elif code == "fr":
        import i18n_fr as m
    elif code == "pt":
        import i18n_pt as m
    elif code == "uk":
        import i18n_uk as m
    elif code == "zh":
        import i18n_zh as m
    elif code == "ja":
        import i18n_ja as m
    elif code == "hi":
        import i18n_hi as m
    elif code == "ar":
        import i18n_ar as m
    else:
        raise ImportError(code)
    return m


def _(s):
    return _T.get(s, s) if _T else s


def name_of(code):
    return dict(LANGS).get(code, code)


load(os.environ.get("RDNA3_LANG") or saved_lang() or _system_lang())
