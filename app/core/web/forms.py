"""Form models: every submitted form is validated on the server with unknown fields refused
(CORE-09, SECURITY_BASELINE §7).

The CSRF token is a declared field so that ``extra="forbid"`` accepts it, but it is optional
here: the token may come in the ``X-CSRF-Token`` header instead (§7), and its presence and value
are enforced by the CSRF dependency of every write route, not by the form model."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Csrf = Annotated[str, Field(max_length=128)]
Secret = Annotated[str, Field(max_length=128)]
Reason = Annotated[str, Field(min_length=3, max_length=256)]
IsoDate = Annotated[str, Field(max_length=10, pattern=r"^(|\d{4}-\d{2}-\d{2})$")]
# Text a person types where blanks are no value: trimmed before its length is checked, so a name
# or reason of spaces is refused, not stored empty.
TrimmedReason = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=3, max_length=256)
]
OriginKind = Annotated[str, Field(pattern=r"^(manual|confirmed)$")]
ConfirmedBy = Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)]


class FormModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    csrf_token: Csrf = ""


class LoginForm(FormModel):
    login: Annotated[str, Field(max_length=64)]
    password: Secret


class CodeForm(FormModel):
    code: Annotated[str, Field(max_length=32)]


class AccessForm(FormModel):
    password: Secret = ""
    confirm: Secret = ""


class EmptyForm(FormModel):
    pass


class PasswordChangeForm(FormModel):
    current: Secret
    password: Secret
    confirm: Secret


class SessionEndForm(FormModel):
    session_id: Annotated[str, Field(max_length=20, pattern=r"^(others|\d{1,18})$")]


class ReconfirmForm(FormModel):
    password: Secret
    code: Annotated[str, Field(max_length=6)]


class NewUserForm(FormModel):
    login: Annotated[str, Field(max_length=64)]
    display_name: Annotated[str, Field(min_length=1, max_length=128)]
    roles: Annotated[list[Annotated[str, Field(max_length=64)]], Field(max_length=40)] = []


class UserForm(FormModel):
    login: Annotated[str, Field(max_length=64)]
    display_name: Annotated[str, Field(min_length=1, max_length=128)]
    is_active: Annotated[str | None, Field(max_length=2, pattern=r"^on$")] = None


class RolesForm(FormModel):
    roles: Annotated[list[Annotated[str, Field(max_length=64)]], Field(max_length=40)] = []


class ReasonForm(FormModel):
    reason: Reason


class AuditExportForm(FormModel):
    login: Annotated[str, Field(max_length=64)] = ""
    module: Annotated[str, Field(max_length=32, pattern=r"^[a-z_]*$")] = ""
    action: Annotated[str, Field(max_length=64, pattern=r"^[a-z_.]*$")] = ""
    outcome: Annotated[str, Field(max_length=8, pattern=r"^(|success|failure|denied)$")] = ""
    date_from: IsoDate = ""
    date_to: IsoDate = ""


class SettingForm(FormModel):
    value: Annotated[str, Field(max_length=256)]
    comment: Annotated[str, Field(max_length=256)] = ""


class CredentialsForm(FormModel):
    """New credentials of an integration plus the administrator's re-confirmation (D-64)."""

    account: Annotated[str, Field(min_length=1, max_length=64)]
    username: Annotated[str, Field(min_length=1, max_length=128)]
    new_password: Annotated[str, Field(min_length=1, max_length=128)]
    password: Secret
    code: Annotated[str, Field(max_length=6)]


class RunNowForm(FormModel):
    dataset: Annotated[str, Field(pattern=r"^[a-z_]{1,32}$")]


class RightsMarkForm(FormModel):
    mark: Annotated[str, Field(pattern=r"^(none|development|verified)$")]
    # The version the administrator saw: the mark is refused if another one is active now.
    version: Annotated[int, Field(ge=1, le=1_000_000)]
    password: Secret
    code: Annotated[str, Field(max_length=6)]
