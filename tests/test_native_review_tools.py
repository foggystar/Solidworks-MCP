"""COM fakes exercise reads and restoration on every platform."""
from pathlib import Path
import sys
from types import SimpleNamespace as Obj

import pytest


@pytest.fixture(autouse=True)
def stub_connect(sw_connect, monkeypatch):
    monkeypatch.setitem(sys.modules, "scripts.sw_connect", sw_connect)


def test_sketch_is_not_just_dimensions():
    from scripts.sw_review_tools.native import sketch_info
    blocks = [Obj(Name="cell", Scale2=1.11, Angle=0, InstancePosition=Obj(ArrayData=(.004, 0, 0)))]
    sketch = Obj(GetSketchSegments=[Obj(GetType=0, ConstructionGeometry=True)],
                 GetConstrainedStatus=3, GetSketchBlockInstances=blocks,
                 RelationManager=Obj(GetRelations=lambda _: [Obj(GetRelationType=9)]))
    f = Obj(Name="profile", GetTypeName2="ProfileFeature", GetSpecificFeature2=sketch,
            GetFirstDisplayDimension=None, GetParents=[])
    result = sketch_info(f)
    assert result["state"] == "fully" and result["construction"] == 1
    assert result["relations"] == {"coincident": 1}
    assert result["blocks"][0]["scale"] == 1.11
    assert result["blocks"][0]["position_mm"] == [4, 0, 0]


def test_dependencies_ice_and_end_conditions():
    from scripts.sw_review_tools.native import dependencies
    f = Obj(Name="slot", GetTypeName2="ICE", GetTypeName="Cut", GetFirstDisplayDimension=None,
            GetParents=[Obj(Name="round", GetTypeName2="Fillet")], GetChildren=[],
            GetDefinition=Obj(GetEndCondition=lambda forward: 0 if forward else 1,
                              GetDepth=lambda _: .003, BothDirections=True))
    report = dependencies(Obj(Extension=Obj(ListExternalFileReferencesCount=2)), f)
    assert report["type"] == "Cut"
    assert report["ends"] == {"forward": {"condition": "blind", "depth_mm": 3},
                              "reverse": {"condition": "through_all"}}
    assert report["finishing_parents"] == ["round"]
    assert report["document_external_reference_count"] == 2


def test_mate_extracts_only_real_cylinder_diameter(monkeypatch):
    from scripts.sw_review_tools import native
    surface = Obj(IsCylinder=True, CylinderParams=[0, 0, 0, 1, 0, 0, .0041])
    ent = Obj(ReferenceComponent=Obj(Name2="rod"), Reference=Obj(GetSurface=surface, GetFeature=Obj(Name="hole")))
    mate = Obj(GetMateEntityCount=2, MateEntity=[ent, Obj()].__getitem__)
    f = Obj(Name="mate", GetTypeName2="MateConcentric", GetSpecificFeature2=mate, GetNextSubFeature=None)
    group = Obj(GetTypeName2="MateGroup", GetFirstSubFeature=f)
    monkeypatch.setattr(native, "features", lambda m: [group])
    row = native.mate_info(Obj(GetType=2), component_name="rod")["mates"][0]
    assert [ent["diameter_mm"] for ent in row["entities"]] == [8.2, None]
    with pytest.raises(ValueError):
        native.mate_info(Obj(GetType=2), mate_name="absent")


def test_types_and_units_preserved_across_model_diff():
    from scripts.sw_review_tools.native import dimension
    from scripts.sw_review_tools.files import difference
    assert dimension(.0082, 6) == (8.2, "mm")
    assert dimension(20, 13) == (20, "scalar")
    assert dimension(3.141592653589793, 3) == (180, "deg")
    report = difference({"dimensions": {"D@X": {"value": 8, "unit": "mm"}}},
                        {"dimensions": {"D@X": {"value": 8, "unit": "deg"}}})
    assert report["changes"]["dimensions"]["D@X"][1]["unit"] == "deg"


def test_audit_summary_counts_only_this_page_and_keeps_errors_separate():
    from scripts.sw_review_tools.files import page_summary
    rows = [{"status": "review", "sketch_count": 3, "sketch_flags": [{"state": "under"}]},
            {"sheets": ["sheet1"]}, {"status": "error"}]
    assert page_summary(rows) == dict(files=3, sketches=3, flagged_sketches=1,
                                      statuses={"review": 1, "drawing": 1, "error": 1})


def test_project_filters_locks_and_backups_and_escapes_report(tmp_path):
    from scripts.sw_review_tools.files import project_paths, local_path, write_report
    for file in ("a.SLDPRT", "~$lock.SLDPRT", "x.txt", "sub/b.sldasm", "_backup_old/b.sldprt"):
        p = tmp_path/file
        p.parent.mkdir(exist_ok=True)
        p.touch()
    assert [p.name for p in project_paths(tmp_path, True)] == ["a.SLDPRT", "b.sldasm"]
    assert [p.name for p in project_paths(tmp_path, False)] == ["a.SLDPRT"]
    for bad in ("relative.SLDPRT", str(tmp_path/"x.txt"), str(tmp_path/"~$lock.SLDPRT")):
        with pytest.raises(ValueError):
            local_path(bad)
    data = {"files": [{"path": "<script>unexpected</script>"}]}
    first = Path(write_report(tmp_path, data))
    assert "<script>" not in first.read_text(encoding="utf-8")
    assert first != Path(write_report(tmp_path, data))


def test_no_closing_user_documents_and_no_title_collision(tmp_path, monkeypatch):
    from scripts.sw_review_tools import files
    path = tmp_path / "part.SLDPRT"
    other = tmp_path / "sub" / path.name
    doc = Obj(GetPathName=str(path), GetSaveFlag=False)
    sw = Obj(GetDocuments=[doc], ActiveDoc=doc)
    with files.native_file(sw, path, False) as (existing, source):
        assert source == "open_document" and existing is doc
    with pytest.raises(ValueError, match="同名"):
        with files.native_file(sw, other, False):
            pytest.fail()
    doc.GetSaveFlag = True
    with pytest.raises(ValueError, match="未保存"):
        with files.native_file(sw, path, False):
            pytest.fail()


@pytest.mark.parametrize("dirty", [True, False])
def test_background_restores_visibility_and_never_closes_dirty(tmp_path, monkeypatch, dirty):
    from scripts.sw_review_tools import files
    path = tmp_path / "new.SLDPRT"
    calls = []
    doc = Obj(GetPathName=str(path), GetSaveFlag=dirty, GetTitle=path.name, IsOpenedReadOnly=True)
    sw = Obj(GetDocuments=[], ActiveDoc=None, GetDocumentVisible=lambda _: True,
             DocumentVisible=lambda flag, k: calls.append(flag), CloseDoc=calls.append)
    monkeypatch.setattr(sys.modules["scripts.sw_connect"], "open_document", lambda *a, **kw: doc)
    with pytest.raises(files.StopReview if dirty else KeyError):
        with files.native_file(sw, path, False):
            raise KeyError("read failed")
    assert calls == ([False, True] if dirty else [False, True, path.name])


def test_active_feature_iteration_excludes_suppressed_and_duplicate_display_nodes(monkeypatch):
    from scripts.sw_review_tools.native import features
    active = Obj(IsSuppressed=False)
    def tree(model, include_subfeatures):
        yield active, 0
        yield Obj(IsSuppressed=True), 0
        if include_subfeatures:
            yield active, 1
    monkeypatch.setitem(sys.modules, "scripts.sw_assembly", Obj(iter_feature_tree=tree))
    assert list(features(None)) == [active]


def test_comment_equations_do_not_hide_valid_drives():
    from scripts.sw_inspection import _parameters
    equations = ["'note", '"wall"=2mm', '"D1@slot"="wall"']
    mgr = Obj(Equation=equations.__getitem__, GetCount=3, Disabled=lambda i: False, GlobalVariable=lambda i: i == 1)
    rows, names, unused = _parameters(Obj(GetEquationMgr=mgr))
    assert rows[0]["comment"] and names == ["wall"] and unused == []


def test_command_flag_restored_on_error():
    from scripts.sw_review_tools.native import native_reads
    sw = Obj(CommandInProgress=False)
    with pytest.raises(KeyError):
        with native_reads(sw):
            assert sw.CommandInProgress
            raise KeyError()
    assert not sw.CommandInProgress
