"""Proveedores de IA: solo `urllib` + `json`, sin dependencias nuevas.

GitHub Models (https://docs.github.com/en/rest/models/inference): `POST` compatible con OpenAI
chat completions, con `Authorization: Bearer <token>`, `Accept: application/vnd.github+json` y
`X-GitHub-Api-Version`. El token (PAT de grano fino) necesita el permiso `models:read`.
"""
from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.request
from typing import ClassVar, Protocol

from afm.i18n import tr

DEFAULT_ENDPOINT = "https://models.github.ai/inference/chat/completions"
GITHUB_API_VERSION = "2022-11-28"
DEFAULT_MODEL = "openai/gpt-4.1-mini"
TEMPERATURE = 0.1


class AIError(Exception):
    """Fallo al hablar con la IA; el mensaje está en español y es apto para mostrarlo."""


class Provider(Protocol):
    name: str

    def complete(self, system: str, user: str) -> str:
        """Devuelve el texto de la respuesta del modelo."""
        ...


def _server_detail(err: urllib.error.HTTPError) -> str:
    """Mensaje de error del cuerpo de la respuesta, si lo hay (recortado)."""
    try:
        data = json.loads(err.read().decode("utf-8", "replace"))
        err_obj = data.get("error") if isinstance(data, dict) else None
        msg = err_obj.get("message") if isinstance(err_obj, dict) else err_obj
        return str(msg)[:200] if msg else ""
    except (ValueError, OSError, AttributeError):
        return ""


class GitHubModelsProvider:
    name = "github"
    default_model: ClassVar[str] = DEFAULT_MODEL

    def __init__(self, token: str, model: str, endpoint: str = DEFAULT_ENDPOINT,
                 timeout: float = 30) -> None:
        token = (token or "").strip()
        if not token or any(ord(c) < 33 or ord(c) > 126 for c in token):
            raise AIError(tr("AI", "El token no es válido."))
        self.token = token
        self.model = model
        self.endpoint = endpoint
        self.timeout = timeout

    def complete(self, system: str, user: str) -> str:
        body = json.dumps({
            "model": self.model,
            "temperature": TEMPERATURE,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
        }).encode("utf-8")
        req = urllib.request.Request(self.endpoint, data=body, method="POST", headers={
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "Content-Type": "application/json",
            "User-Agent": "afm",
        })
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:  # antes que URLError, de la que hereda
            raise AIError(self._http_message(e)) from e
        except ssl.SSLError as e:
            raise AIError(tr("AI", "Error de SSL al conectar con la IA: {}").format(e)) from e
        except urllib.error.URLError as e:
            if isinstance(e.reason, ssl.SSLError):
                raise AIError(
                    tr("AI", "Error de SSL al conectar con la IA: {}").format(e.reason)) from e
            raise AIError(tr("AI", "No se pudo conectar con la IA: {}").format(e.reason)) from e
        except TimeoutError as e:
            raise AIError(tr("AI", "La IA no ha respondido a tiempo.")) from e
        except OSError as e:
            raise AIError(tr("AI", "No se pudo conectar con la IA: {}").format(e)) from e
        try:
            content = json.loads(raw.decode("utf-8"))["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise AIError(tr("AI", "La respuesta de la IA no tiene el formato esperado.")) from e
        if not isinstance(content, str):
            raise AIError(tr("AI", "La respuesta de la IA no tiene el formato esperado."))
        return content

    @staticmethod
    def _http_message(e: urllib.error.HTTPError) -> str:
        if e.code in (401, 403):
            return tr("AI", "El token no es válido o no tiene permiso (necesita «models:read»).")
        if e.code == 429:
            return tr("AI", "Se ha alcanzado el límite de uso de la IA. Inténtalo más tarde.")
        detail = _server_detail(e)
        msg = tr("AI", "La IA ha devuelto un error HTTP {}.").format(e.code)
        return f"{msg} {detail}" if detail else msg


# Registro de proveedores: nombre -> clase `(token, model, ...)`. Para sumar otros más adelante.
PROVIDERS: dict[str, type[GitHubModelsProvider]] = {"github": GitHubModelsProvider}
