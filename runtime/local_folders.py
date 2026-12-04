"""Read the launcher host's folders for the local console picker."""
import os
from pathlib import Path


def available_drives():
    if os.name != "nt":
        return []
    from ctypes import windll
    mask = windll.kernel32.GetLogicalDrives()
    return [f"{chr(65+index)}:\\" for index in range(26) if mask & (1 << index)]


def browse_folders(requested, workspace):
    home = Path.home()
    if requested is None:
        folder = home
    elif isinstance(requested, str) and 0 < len(requested) <= 4096 and "\0" not in requested:
        try:
            folder = Path(requested).expanduser()
        except RuntimeError:
            raise ValueError("Enter an absolute folder location") from None
        if not folder.is_absolute():
            raise ValueError("Enter an absolute folder location")
    else:
        raise ValueError("Enter an absolute folder location")

    folders = []
    try:
        folder = folder.resolve(strict=True)
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                try:
                    if entry.is_dir():
                        folders.append({"name":entry.name, "path":entry.path})
                except OSError:
                    continue
    except (OSError, RuntimeError):
        raise ValueError("Could not open this folder. Choose another location.") from None

    folders.sort(key=lambda entry: (entry["name"].casefold(), entry["name"]))
    root = folder.drive.upper() + folder.root if os.name=="nt" and len(folder.drive)==2 else folder.anchor
    return {
        "path":str(folder),
        "parent":str(folder.parent) if folder != folder.parent else None,
        "workspace":str(workspace.resolve()),
        "drives":available_drives(),
        "root":root,
        "folders":folders,
    }
