# DO NOT MODIFY - copied from freeshard-controller

import urllib.parse

from jinja2 import Environment
from pydantic import BaseModel, field_validator

ALLOWED_URL_SCHEMES = {"http", "https"}


class EmailBlock(BaseModel):
    def render(self, env: Environment) -> str:
        raise NotImplementedError

    def to_plaintext(self) -> str:
        raise NotImplementedError


class ParagraphBlock(EmailBlock):
    text: str
    centered: bool = False
    muted: bool = False

    def render(self, env: Environment) -> str:
        template = env.get_template("paragraph.html")
        return template.render(text=self.text, centered=self.centered, muted=self.muted)

    def to_plaintext(self) -> str:
        return self.text


class ButtonBlock(EmailBlock):
    text: str
    url: str
    fullWidth: bool = False

    @field_validator("url")
    @classmethod
    def _url_is_http_or_https(cls, value: str) -> str:
        # Every in-repo caller passes a URL it built itself; send_email.py is the
        # first path where it is caller-controlled, so this guards against a
        # scheme such as javascript: or data: reaching the rendered <a href>.
        scheme = urllib.parse.urlsplit(value).scheme.lower()
        if scheme not in ALLOWED_URL_SCHEMES:
            raise ValueError(f"url must use one of {sorted(ALLOWED_URL_SCHEMES)}")
        return value

    def render(self, env: Environment) -> str:
        template = env.get_template("button.html")
        return template.render(text=self.text, url=self.url, fullWidth=self.fullWidth)

    def to_plaintext(self) -> str:
        return f"{self.text}: {self.url}"
