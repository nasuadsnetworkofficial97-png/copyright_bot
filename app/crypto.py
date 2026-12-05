from cryptography.fernet import Fernet
from .config import settings
_f = Fernet(settings.fernet_key.encode())
def enc(v: str) -> str: return _f.encrypt(v.encode()).decode()
def dec(v: str) -> str: return _f.decrypt(v.encode()).decode()
