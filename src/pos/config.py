"""Configuración leída de variables de entorno (prefijo POS_) o del archivo .env."""

import contextlib
import secrets
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Ajustes(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="POS_", env_file=".env", extra="ignore")

    data_dir: Path = Path("var")
    host: str = "127.0.0.1"
    port: int = 8000
    entorno: Literal["dev", "prod"] = "dev"
    zona_horaria: str = "America/Mexico_City"
    # Minutos de inactividad antes de pedir el PIN otra vez.
    minutos_sesion: int = 12 * 60

    # Asistente (fase 10): Ollama en esta misma máquina. El modelo depende de la RAM.
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_modelo: str = "qwen2.5:3b-instruct"
    ollama_segundos: int = 120

    # Báscula (fase 11). Puerto vacío = sin báscula (el peso se escribe a mano).
    # Ejemplos: "/dev/ttyUSB0" (Fedora), "COM3" (Windows) o "simulada:0.750" para probar.
    bascula_puerto: str = ""
    bascula_baudios: int = 9600
    bascula_formato: str = "8N1"  # bits de datos, paridad y parada (según el manual)
    # Vacío = la báscula manda el peso sola; si no, lo que hay que enviarle ("P", "W<CR>"…).
    bascula_comando: str = ""
    bascula_unidad: Literal["kg", "g"] = "kg"  # la que se supone si la línea no la trae
    bascula_segundos: float = 2.0

    # Respaldos (fase 13). Vacío = <data_dir>/respaldos. La copia extra (USB u otro disco) es
    # opcional; si no está conectada, el respaldo local se hace igual y se avisa.
    respaldo_dir: Path | None = None
    respaldo_extra: Path | None = None

    # HTTPS (fase 13, opcional). Si la app se sirve con certificado, la cookie de sesión se
    # marca como segura (solo viaja cifrada). Ver deploy/tls/.
    cookie_segura: bool = False

    # Impresora de tickets (fase 15). Vacío = sin impresora (el comprobante se ve en pantalla).
    # "/dev/usb/lp0" (USB en Fedora), "tcp:192.168.1.60:9100" (red), "archivo:RUTA" o "simulada".
    impresora: str = ""
    impresora_papel: Literal[58, 80] = 58  # ancho del rollo en mm
    # Tabla de caracteres para acentos y ñ: PC850 es la 2 en casi todas (Epson y compatibles).
    impresora_codificacion: str = "cp850"
    impresora_tabla: int = 2
    impresora_cajon: bool = False  # hay cajón de dinero conectado a la impresora
    impresora_automatica: bool = False  # imprimir el ticket al cobrar sin preguntar
    impresora_segundos: float = 5.0

    # Timbrado de la factura global (fase 16). Vacío = sin conexión (solo XML sin timbrar).
    # "facturama-pruebas" (sandbox: CFDI de prueba, sin validez), "facturama" (producción),
    # "simulado" (no sale a internet; para practicar) o "simulado-sin-internet" (falla siempre).
    # El usuario y la contraseña son los de la cuenta de Facturama: van en el .env de
    # /etc/pos-miscelanea (root:pos, 640), nunca en el repositorio.
    facturador: str = ""
    facturama_usuario: str = ""
    facturama_contrasena: SecretStr = SecretStr("")
    facturador_segundos: float = 40.0

    @field_validator("respaldo_dir", "respaldo_extra", mode="before")
    @classmethod
    def _vacio_es_none(cls, v):
        return None if v in ("", None) else v

    @property
    def carpeta_respaldos(self) -> Path:
        return self.respaldo_dir or self.data_dir / "respaldos"

    @property
    def ruta_db(self) -> Path:
        return self.data_dir / "pos.db"

    @property
    def url_db(self) -> str:
        return f"sqlite:///{self.ruta_db.resolve().as_posix()}"

    def secreto_sesion(self) -> str:
        """Llave para firmar la cookie de sesión. Se genera una vez y vive junto a la base
        (fuera del repositorio)."""
        ruta = self.data_dir / "secreto_sesion"
        if not ruta.exists():
            ruta.write_text(secrets.token_hex(32), encoding="ascii")
            with contextlib.suppress(OSError):
                ruta.chmod(0o600)
        return ruta.read_text(encoding="ascii").strip()
