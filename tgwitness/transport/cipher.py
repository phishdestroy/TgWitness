"""Telegram's cipher at full speed on Windows.

Telethon takes AES-IGE from cryptg or from the system's libssl. Windows has neither, so every downloaded part would be
decrypted in Python: more than a second for 512 KB, with the whole program waiting. The OpenSSL library that comes with
Python can do the same."""
import ctypes
import logging
import os

from telethon.crypto import AES, aes, libssl

LOG = logging.getLogger("tgwitness.cipher")


class Key(ctypes.Structure):
    _fields_ = [("rounds_keys", ctypes.c_uint32 * 60), ("rounds", ctypes.c_uint)]


def functions(library):
    def run(data, key, iv, encrypt):
        schedule, out, vector = Key(), ctypes.create_string_buffer(len(data)), ctypes.create_string_buffer(bytes(iv), len(iv))
        prepare = library.AES_set_encrypt_key if encrypt else library.AES_set_decrypt_key
        if prepare(bytes(key), 8 * len(key), ctypes.byref(schedule)):
            raise ValueError("The key was not accepted")
        library.AES_ige_encrypt(bytes(data), out, ctypes.c_size_t(len(data)), ctypes.byref(schedule), vector, int(encrypt))
        return out.raw

    return (lambda data, key, iv: run(data, key, iv, False)), (lambda data, key, iv: run(data, key, iv, True))


def install():
    """Returns whether Telethon now uses a fast cipher. The library is used only if it gives the same bytes as Python."""
    if aes.cryptg or libssl.decrypt_ige and libssl.encrypt_ige:
        return True
    if os.name != "nt":
        return False
    try:
        import ssl  # noqa: F401 - loads the library with this name
        decrypt, encrypt = functions(ctypes.CDLL("libcrypto-3.dll"))
        key, iv, text = os.urandom(32), os.urandom(32), os.urandom(64)
        sealed = AES.encrypt_ige(text, key, iv)
        if encrypt(text, key, iv) != sealed or decrypt(sealed, key, iv) != text:
            raise ValueError("The library gives another result")
    except (AttributeError, OSError, ValueError) as exc:
        LOG.info("Telegram data is decrypted in Python, which is slower: %s", type(exc).__name__)
        return False
    libssl.decrypt_ige, libssl.encrypt_ige = decrypt, encrypt
    return True
