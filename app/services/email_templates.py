"""Email templates: a plain-text version (always) + a simple branded HTML version.

Kept as small Python functions (no template engine): every value is HTML-escaped,
links are built by the server only.
"""

from dataclasses import dataclass
from html import escape


@dataclass(frozen=True)
class RenderedEmail:
    subject: str
    text: str
    html: str


def _layout(title: str, paragraphs: list[str], button: tuple[str, str] | None, footer: str) -> str:
    body = "".join(f'<p style="margin:0 0 14px;line-height:1.55">{p}</p>' for p in paragraphs)
    if button:
        label, url = button
        body += (
            f'<p style="margin:24px 0"><a href="{escape(url, quote=True)}" '
            'style="background:linear-gradient(110deg,#c9c1ff,#e98bf5,#8ff3e1);color:#0b0717;'
            'text-decoration:none;padding:12px 20px;border-radius:10px;font-weight:600;display:inline-block">'
            f"{escape(label)}</a></p>"
            f'<p style="margin:0 0 14px;font-size:12px;color:#8a8aa0">Or copy this link: {escape(url)}</p>'
        )
    return (
        '<!doctype html><html><body style="margin:0;background:#05060a;font-family:Segoe UI,Arial,sans-serif">'
        '<div style="max-width:560px;margin:0 auto;padding:32px 20px">'
        '<p style="color:#b9b0ff;font-weight:700;letter-spacing:.04em;margin:0 0 20px">CharikaIA</p>'
        '<div style="background:#10131c;border:1px solid #23263a;border-radius:16px;padding:28px;color:#e6e6ef">'
        f'<h1 style="font-size:20px;margin:0 0 16px;color:#fff">{escape(title)}</h1>{body}</div>'
        f'<p style="font-size:12px;color:#6b6b80;margin:18px 4px">{escape(footer)}</p>'
        "</div></body></html>"
    )


def verification(name: str, link: str, hours: int) -> RenderedEmail:
    return RenderedEmail(
        subject="Confirm your email address",
        text=(
            f"Hello {name},\n\nConfirm your email address for CharikaIA:\n{link}\n\n"
            f"The link expires in {hours} hours. If you didn't create an account, ignore this email."
        ),
        html=_layout(
            "Confirm your email address",
            [f"Hello {escape(name)},", "Please confirm that this is your email address."],
            ("Confirm my email", link),
            f"The link expires in {hours} hours. If you didn't create an account, ignore this email.",
        ),
    )


def password_reset(name: str, link: str, minutes: int) -> RenderedEmail:
    return RenderedEmail(
        subject="Reset your password",
        text=(
            f"Hello {name},\n\nUse this link to choose a new password:\n{link}\n\n"
            f"The link expires in {minutes} minutes and works once. "
            "If you did not ask for this, ignore this email."
        ),
        html=_layout(
            "Reset your password",
            [f"Hello {escape(name)},", "Someone (hopefully you) asked to reset your CharikaIA password."],
            ("Choose a new password", link),
            f"The link expires in {minutes} minutes and works once. If you did not ask for this, ignore this email.",
        ),
    )


def invitation(inviter: str, organization: str, role: str, link: str, days: int) -> RenderedEmail:
    return RenderedEmail(
        subject=f"{inviter} invited you to {organization} on CharikaIA",
        text=(
            f"Hello,\n\n{inviter} invited you to join {organization} as {role}.\n\n"
            f"Accept the invitation:\n{link}\n\n"
            f"The link expires in {days} days. If you don't know this organization, ignore this email."
        ),
        html=_layout(
            f"Join {organization}",
            [f"<strong>{escape(inviter)}</strong> invited you to join <strong>{escape(organization)}</strong> as <strong>{escape(role)}</strong>."],
            ("See the invitation", link),
            f"The link expires in {days} days. If you don't know this organization, ignore this email.",
        ),
    )


def document_failed(name: str, document: str, reason: str, link: str) -> RenderedEmail:
    return RenderedEmail(
        subject=f"We couldn't read “{document}”",
        text=f"Hello {name},\n\nYour document “{document}” couldn't be processed: {reason}\n\nOpen it: {link}",
        html=_layout(
            "A document couldn't be processed",
            [f"Hello {escape(name)},", f"Your document <strong>{escape(document)}</strong> couldn't be processed:", escape(reason)],
            ("Open the document", link),
            "You receive this email because you uploaded this document.",
        ),
    )
