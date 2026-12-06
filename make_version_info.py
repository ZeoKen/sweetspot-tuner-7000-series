"""Writes version_info.txt for PyInstaller (--version-file): company, product, version and description in the exe.
Unsigned exes WITHOUT this information look more suspicious to antivirus heuristics (v3.5.9, Malwarebytes "Malware.AI")."""
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
src = open(os.path.join(HERE, "app_ui.py"), encoding="utf-8").read()
ver = re.search(r'APP_VERSION\s*=\s*"v?([\d.]+)"', src).group(1)
nums = [int(x) for x in ver.split(".")] + [0, 0, 0]
t = tuple(nums[:4])
open(os.path.join(HERE, "version_info.txt"), "w", encoding="utf-8").write(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={t}, prodvers={t}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'SpawnItems'),
      StringStruct('FileDescription', 'RX 7000 Sweet-Spot Tuner - finds stable undervolt and memory settings for AMD RX 7000 (RDNA 3) cards'),
      StringStruct('FileVersion', '{ver}'),
      StringStruct('InternalName', 'RX7000_SweetSpot_Tuner'),
      StringStruct('LegalCopyright', 'Copyright (c) 2026 SpawnItems - MIT License'),
      StringStruct('OriginalFilename', 'RX7000_SweetSpot_Tuner.exe'),
      StringStruct('ProductName', 'RX 7000 Sweet-Spot Tuner'),
      StringStruct('ProductVersion', '{ver}'),
      StringStruct('Comments', 'Open source: https://gitlab.com/spawnitems-group/sweetspot-tuner')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""")
print("version_info.txt", ver)
