"""Local title choice, writable while the generation worker owns its journal."""
import json
from filelock import FileLock

from .registry import atomic_json, safe_path


def preference(folder,project):
    path=safe_path(folder/"title-preference.json",folder)
    if not path.is_file():
        return {"enabled":project["brief"].get("top_title_enabled",project["config"].get("fixed_top_title",False)),
                "revision":0}
    saved=json.loads(path.read_bytes())
    if type(saved.get("enabled")) is not bool or type(saved.get("revision")) is not int or saved["revision"] < 1:
        from .studio_projects import StudioError
        raise StudioError("저장된 상단 제목 설정을 확인하세요.")
    return saved


def change_preference(store,identifier,data):
    from .studio_projects import StudioError
    from .studio_delete import RECEIPT
    if (set(data)!={"top_title_enabled","expected_revision"} or type(data["top_title_enabled"]) is not bool
            or type(data["expected_revision"]) is not int):
        raise StudioError("상단 제목 설정을 다시 확인하세요.")
    folder=store.folder(identifier)
    if not folder.is_dir():
        raise StudioError("작품을 찾을 수 없습니다.")
    with FileLock(safe_path(folder/"title-preference.lock",folder)):
        if safe_path(folder/RECEIPT,folder).exists():
            raise StudioError("삭제 중인 작품입니다.")
        p=store.read(identifier)
        current=preference(folder,p)
        if current["enabled"] != data["top_title_enabled"]:
            if current["revision"] != data["expected_revision"]:
                raise StudioError("다른 화면에서 제목 설정을 바꿨습니다. 최신 설정을 확인하세요.")
            atomic_json(folder/"title-preference.json",
                        {"enabled":data["top_title_enabled"],"revision":current["revision"]+1},folder)
    return store.view(identifier)


def begin_edit(folder,p):
    """Freeze the setting at the same point the GUI first reports composition."""
    from .studio_projects import save
    from .studio_title_layout import set_project_title_option
    with FileLock(safe_path(folder/"title-preference.lock",folder)):
        record=p.get("title_render_snapshot") or {}
        if record.get("generation") != p["generation"]:
            choice=preference(folder,p)
            sealed=safe_path(folder/f"edit-{p['generation']}"/"verified-edit.json",folder)
            if choice["revision"] and not sealed.exists():
                set_project_title_option(p,choice["enabled"])
            p["title_render_snapshot"]={"generation":p["generation"],"revision":choice["revision"],
                "enabled":p["plan"].get("top_title_enabled",bool(p["plan"].get("fixed_top_title"))
                                        and p["plan"].get("dialogue_enabled",True))}
        save(folder,p)
