"""The contract must not offer code execution, arbitrary file upload or download, or unrestricted HTTP."""
import typing
from pilot.workflows import models as M


def test_no_code_or_upload_or_generic_http_nodes():
    step_types = {t.model_fields["action"].annotation.__args__[0] for t in typing.get_args(typing.get_args(M.Step)[0])}
    assert step_types == {"api.request", "browser.session", "control.validate", "control.branch", "control.stop", "control.require_reconciliation", "verify.check", "data.transform", "document.check", "control.claim_identity"}
    ops = {t.model_fields["op"].annotation.__args__[0] for t in typing.get_args(typing.get_args(M.BrowserOp)[0])}
    assert not ({"evaluate", "eval", "js", "upload", "set_input_files", "download", "goto_url", "force_click"} & ops)
    assert {"navigate", "login", "fill", "select", "click", "wait_for", "read", "lookup_customer", "lookup_record", "observe_submit_result",
            "lookup_supplier", "upload_documents"} == ops


def test_the_document_upload_operation_cannot_name_a_file():
    """The one upload (Phase 5) takes documents from a source connection: there is no field for a host path or a URL."""
    import pytest
    from pydantic import ValidationError
    assert set(M.OpUploadDocuments.model_fields) == {"op", "source", "supplier", "documents", "content_path", "max_bytes"}
    op = {"op": "upload_documents", "source": "procurement", "supplier": {"ref": "input.supplier_id"}, "documents": {"ref": "input.files"}, "content_path": "/suppliers/{id}/documents/{doc_id}/content"}
    M.OpUploadDocuments.model_validate(op)
    for bad in ({**op, "path": "C:/secret.txt"}, {**op, "content_path": "http://evil.example/x"}, {**op, "content_path": "../../etc/passwd"}):
        with pytest.raises(ValidationError): M.OpUploadDocuments.model_validate(bad)


def test_api_step_cannot_take_a_full_url():
    import pytest
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        M.ApiRequestStep.model_validate({"id": "a", "action": "api.request", "connection": "c", "method": "GET", "path": "http://evil.example/x"})
    with pytest.raises(ValidationError):
        M.ApiRequestStep.model_validate({"id": "a", "action": "api.request", "connection": "c", "method": "DELETE", "path": "/x"})


def test_locators_are_semantic_only():
    import pytest
    from pydantic import ValidationError
    with pytest.raises(ValidationError): M.Locator.model_validate({"by": "css", "name": "#x"})
    with pytest.raises(ValidationError): M.Locator.model_validate({"by": "xpath", "name": "//a"})
