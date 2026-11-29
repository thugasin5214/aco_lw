"""Document work must work without weakening shell approvals or crossing run boundaries."""

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, FloatObject, NameObject, TextStringObject
from test_agent import call, env, last_run, run_all  # noqa: F401
from test_toolbox import tool_result, wait_until

from video_agent.document_tools import current_time, validate_document_url
from video_agent.toolbox import Toolbox


@pytest.fixture
def tb(tmp_path):
    cfg = SimpleNamespace(
        data_dir=tmp_path,
        skills_dir=tmp_path / "skills",
        agent_skill_dirs=[],
        mcp_servers={},
        tool_workers=1,
    )
    return Toolbox(
        cfg, SimpleNamespace(resolve=lambda *args: None, studio=SimpleNamespace(store=None))
    )


def form(path, *, xfa=False, encrypted=False):
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = writer._add_object(
        DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
    )
    field = writer._add_object(
        DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject("/Widget"),
                NameObject("/FT"): NameObject("/Tx"),
                NameObject("/T"): TextStringObject("FullName"),
                NameObject("/V"): TextStringObject(""),
                NameObject("/DA"): TextStringObject("/Helv 10 Tf 0 g"),
                NameObject("/Rect"): ArrayObject([FloatObject(x) for x in (30, 700, 300, 725)]),
            }
        )
    )
    page[NameObject("/Annots")] = ArrayObject([field])
    acro = DictionaryObject(
        {
            NameObject("/Fields"): ArrayObject([field]),
            NameObject("/DR"): DictionaryObject(
                {NameObject("/Font"): DictionaryObject({NameObject("/Helv"): font})}
            ),
            NameObject("/DA"): TextStringObject("/Helv 10 Tf 0 g"),
        }
    )
    if xfa:
        acro[NameObject("/XFA")] = TextStringObject("<synthetic-xfa/>")
    writer._root_object[NameObject("/AcroForm")] = writer._add_object(acro)
    if encrypted:
        writer.encrypt("", "owner-only", algorithm="AES-256")
    writer.write(path)


def test_local_mkdir_and_literal_search_need_no_shell(tb):
    tb.make_directory("r1", "deliverables")
    tb.write_file("r1", "deliverables/policy.txt", "Canada\nChina: selector only\nCHINA\n")
    result = tb.search_file("r1", "deliverables/policy.txt", "China", 1)
    assert result["matches"] == [{"line": 2, "text": "China: selector only"}]
    assert result["truncated"]
    with pytest.raises(ValueError):
        tb.make_directory("r1", "../r2/escape")
    with pytest.raises(ValueError):
        tb.write_file("r1", str(tb.workdir("r2") / "escape.txt"), "not allowed")
    assert not (tb.workdir("r2") / "escape.txt").exists()


def test_symlink_escape_is_denied(tb, tmp_path):
    (tb.workdir("r1") / "outside").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        tb.make_directory("r1", "outside/escape")


@pytest.mark.parametrize("encrypted", [False, True])
def test_pdf_fills_and_readback_without_changing_original(tb, encrypted):
    original = tb.workdir("r1") / "original.pdf"
    form(original, encrypted=encrypted)
    before = original.read_bytes()
    inspected = tb.inspect_pdf("r1", "original.pdf")
    assert not inspected["xfa"] and "FullName" in inspected["fields"]
    assert "inspect_pdf" in tb.read_file("r1", "original.pdf", 0, 400)["note"]
    result = tb.fill_pdf("r1", "original.pdf", "deliverables/filled.pdf", {"FullName": "LI MEI"})
    assert result["readback_verified"] and result["official_validation"] is False
    assert original.read_bytes() == before
    assert PdfReader(result["path"]).get_fields()["FullName"]["/V"] == "LI MEI"


def test_xfa_and_unknown_field_are_refused_without_output(tb):
    form(tb.workdir("r1") / "xfa.pdf", xfa=True)
    assert tb.inspect_pdf("r1", "xfa.pdf")["xfa"]
    with pytest.raises(ValueError, match="XFA"):
        tb.fill_pdf("r1", "xfa.pdf", "not-filled.pdf", {"FullName": "LI MEI"})
    assert not (tb.workdir("r1") / "not-filled.pdf").exists()
    form(tb.workdir("r1") / "plain.pdf")
    with pytest.raises(ValueError, match="Unknown"):
        tb.fill_pdf("r1", "plain.pdf", "unknown.pdf", {"InventedField": "LI MEI"})
    with pytest.raises(ValueError, match="separate"):
        tb.fill_pdf("r1", "plain.pdf", "plain.pdf", {"FullName": "LI MEI"})


@pytest.mark.parametrize(
    "url",
    [
        "http://www.canada.ca/form.pdf",
        "https://attacker.invalid/form.pdf",
        "https://www.canada.ca.attacker.invalid/form.pdf",
        "https://127.0.0.1/form.pdf",
        "https://www.canada.ca:8188/form.pdf",
        "https://user:pass@www.canada.ca/form.pdf",
        "https://www.canada.ca/form.pdf?passport=secret",
    ],
)
def test_document_download_denies_unapproved_destinations(url):
    with pytest.raises(ValueError):
        validate_document_url(url)


def fake_client(monkeypatch, handler):
    original_client = httpx.Client
    monkeypatch.setattr(
        "video_agent.document_tools.httpx.Client",
        lambda **kwargs: original_client(transport=httpx.MockTransport(handler), **kwargs),
    )


def test_download_checks_redirect_before_sending_and_keeps_provenance(tb, monkeypatch):
    visited = []

    def handler(request):
        visited.append(str(request.url))
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "https://www.canada.ca/form.pdf"})
        return httpx.Response(
            200,
            content=b"%PDF-1.7\nsynthetic blank form",
            headers={"content-type": "application/pdf"},
        )

    fake_client(monkeypatch, handler)
    result = tb.download_document("r1", "https://www.canada.ca/start", "downloads/original.pdf")
    assert len(visited) == 2 and result["bytes"] > 10
    sidecar = json.loads(Path(result["path"] + ".provenance.json").read_text())
    assert sidecar["sha256"] == result["sha256"]
    assert datetime.fromisoformat(result["retrieved_at"]).tzinfo is not None
    assert result["official_validation"] is False


def test_redirect_to_external_host_never_contacts_it(tb, monkeypatch):
    visited = []

    def handler(request):
        visited.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://attacker.invalid/upload"})

    fake_client(monkeypatch, handler)
    with pytest.raises(ValueError):
        tb.download_document("r1", "https://www.canada.ca/start", "form.pdf")
    assert visited == ["https://www.canada.ca/start"]
    assert not (tb.workdir("r1") / "form.pdf").exists()


def test_non_pdf_response_leaves_existing_file_unchanged(tb, monkeypatch):
    path = tb.workdir("r1") / "form.pdf"
    path.write_bytes(b"previous good output")
    fake_client(monkeypatch, lambda r: httpx.Response(200, text="<html>error</html>"))
    with pytest.raises(ValueError, match="not a PDF"):
        tb.download_document("r1", "https://www.canada.ca/form.pdf", "form.pdf")
    assert path.read_bytes() == b"previous good output"


def test_clock_uses_real_timestamp():
    before = datetime.now(UTC)
    result = current_time()
    assert before <= datetime.fromisoformat(result["utc"]) <= datetime.now(UTC)
    assert result["date_utc"] == result["utc"][:10]


def test_agent_document_tasks_run_without_command_approval(env):  # noqa: F811
    studio, make, _ = env
    a, _ = make(
        {"tool_calls": [call("make_directory", {"path": "deliverables"})]},
        {
            "tool_calls": [
                call("write_file", {"path": "deliverables/note.txt", "content": "China policy"})
            ]
        },
        {"tool_calls": [call("search_file", {"path": "deliverables/note.txt", "query": "China"})]},
        {"tool_calls": [call("get_current_time", {})]},
        {"text": "done"},
    )
    a.inbound("web", "prepare documents", lambda *args: None)
    run_all(a)
    run = last_run(studio)
    assert run["status"] == "done"
    assert tool_result(studio, run["id"], "search_file")["matches"][0]["line"] == 1
    assert not any(m["meta"].get("kind") == "approval" for m in studio.store.agent_msgs(run["id"]))
    assert "Trusted clock" in a.runtime.system_prompt(run["project_id"], None)


def test_agent_pdf_fill_runs_in_background_without_shell_approval(env):  # noqa: F811
    studio, make, _ = env
    source = studio.orch.cfg.data_dir / "template.pdf"
    form(source)
    a, _ = make(
        {
            "tool_calls": [
                call(
                    "fill_pdf",
                    {"path": str(source), "output": "filled.pdf", "fields": {"FullName": "LI MEI"}},
                )
            ]
        },
        {"text": "done"},
    )
    a.inbound("web", "fill the supplied form", lambda *args: None)

    def pump():
        run_all(a)
        return last_run(studio)["status"] == "done"

    assert wait_until(pump)
    run = last_run(studio)
    result = tool_result(studio, run["id"], "fill_pdf")
    assert result["readback_verified"] and not result["official_validation"]


@pytest.mark.parametrize(
    "tool,args",
    [
        ("web_fetch", {"url": "https://www.canada.ca/policy"}),
        ("download_document", {"url": "https://www.canada.ca/form.pdf", "path": "form.pdf"}),
    ],
)
def test_network_policy_blocks_before_job_dispatch(env, tool, args):  # noqa: F811
    studio, make, _ = env
    a, _ = make({"tool_calls": [call(tool, args)]}, {"text": "no network"})
    a.runtime.policies.data["execution"]["network"] = False
    a.inbound("web", "offline task", lambda *args: None)
    run_all(a)
    result = tool_result(studio, last_run(studio)["id"], tool)
    assert "network access is disabled" in result["error"]
    assert not any(m["status"] != "done" for m in studio.store.agent_msgs(last_run(studio)["id"]))


def test_long_tool_output_is_valid_json_and_full_payload_is_retrievable(env):  # noqa: F811
    studio, make, _ = env
    source = studio.orch.cfg.data_dir / "large.txt"
    source.write_text("Policy detail\n" * 1500)
    a, _ = make({"tool_calls": [call("read_file", {"path": str(source)})]}, {"text": "done"})
    a.inbound("web", "read policy", lambda *args: None)
    run_all(a)
    run = last_run(studio)
    result = tool_result(studio, run["id"], "read_file")
    assert result["truncated"]
    full = json.loads(Path(result["result_path"]).read_text())
    assert len(full["text"]) > 4000
    assert Path(result["result_path"]).is_relative_to(a.runtime.toolbox.workdir(run["id"]))
    message = next(m for m in studio.store.agent_msgs(run["id"]) if m.get("name") == "read_file")
    assert message["meta"]["full"] == full


def test_web_fetch_provides_actual_retrieval_timestamp(tb, monkeypatch):
    fake_client(
        monkeypatch,
        lambda request: httpx.Response(
            200, text="Current official policy text", headers={"content-type": "text/plain"}
        ),
    )
    before = datetime.now(UTC)
    result = tb.web_fetch("r1", "https://www.canada.ca/policy", 2000)
    assert before <= datetime.fromisoformat(result["retrieved_at"]) <= datetime.now(UTC)


def test_readonly_field_is_refused_before_output(tb):
    from pypdf.generic import NumberObject

    source = tb.workdir("r1") / "readonly.pdf"
    form(source)
    writer = PdfWriter(clone_from=source)
    field = writer._root_object["/AcroForm"]["/Fields"][0].get_object()
    field[NameObject("/Ff")] = NumberObject(1)
    writer.write(source)
    with pytest.raises(ValueError, match="read-only"):
        tb.fill_pdf("r1", "readonly.pdf", "output.pdf", {"FullName": "LI MEI"})
    assert not (tb.workdir("r1") / "output.pdf").exists()


def test_download_size_limit_preserves_existing_output(tb, monkeypatch):
    monkeypatch.setattr("video_agent.document_tools.MAX_DOCUMENT_BYTES", 10)
    fake_client(monkeypatch, lambda request: httpx.Response(200, content=b"%PDF-" + b"a" * 100))
    with pytest.raises(ValueError, match="exceeds"):
        tb.download_document("r1", "https://www.canada.ca/form.pdf", "oversize.pdf")
    assert not (tb.workdir("r1") / "oversize.pdf").exists()


def test_choice_export_values_are_supported(tb):
    source = tb.workdir("r1") / "choice.pdf"
    form(source)
    writer = PdfWriter(clone_from=source)
    field = writer._root_object["/AcroForm"]["/Fields"][0].get_object()
    field[NameObject("/FT")] = NameObject("/Ch")
    field[NameObject("/Opt")] = ArrayObject([TextStringObject("CA"), TextStringObject("US")])
    writer.write(source)
    assert tb.inspect_pdf("r1", "choice.pdf")["fields"]["FullName"]["options"] == ["CA", "US"]
    result = tb.fill_pdf("r1", "choice.pdf", "filled-choice.pdf", {"FullName": "CA"})
    assert result["readback_verified"]


def test_run_root_symlink_is_refused(tb, tmp_path):
    tb.work_root.mkdir(parents=True)
    (tb.work_root / "r1").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="symlink"):
        tb.write_file("r1", "escape.txt", "no")


def test_complex_choice_appearance_is_refused(tb):
    source = tb.workdir("r1") / "paired-choice.pdf"
    form(source)
    writer = PdfWriter(clone_from=source)
    field = writer._root_object["/AcroForm"]["/Fields"][0].get_object()
    field[NameObject("/FT")] = NameObject("/Ch")
    field[NameObject("/Opt")] = ArrayObject(
        [ArrayObject([TextStringObject("CA"), TextStringObject("Canada")])]
    )
    writer.write(source)
    with pytest.raises(ValueError, match="appearance renderer"):
        tb.fill_pdf("r1", "paired-choice.pdf", "output.pdf", {"FullName": "CA"})
    assert not (tb.workdir("r1") / "output.pdf").exists()


def test_checkbox_export_state_readback(tb):
    from pypdf.generic import DecodedStreamObject

    source = tb.workdir("r1") / "checkbox.pdf"
    form(source)
    writer = PdfWriter(clone_from=source)
    field = writer._root_object["/AcroForm"]["/Fields"][0].get_object()
    field[NameObject("/FT")] = NameObject("/Btn")
    field[NameObject("/V")] = NameObject("/Off")
    appearances = DictionaryObject()
    for state in ("/Off", "/Yes"):
        stream = DecodedStreamObject()
        stream.set_data(b"q Q")
        stream.update(
            {
                NameObject("/Type"): NameObject("/XObject"),
                NameObject("/Subtype"): NameObject("/Form"),
                NameObject("/BBox"): ArrayObject([FloatObject(x) for x in (0, 0, 20, 20)]),
            }
        )
        appearances[NameObject(state)] = writer._add_object(stream)
    field[NameObject("/AP")] = DictionaryObject({NameObject("/N"): appearances})
    writer.write(source)
    result = tb.fill_pdf("r1", "checkbox.pdf", "filled-checkbox.pdf", {"FullName": "/Yes"})
    assert result["readback_verified"]
