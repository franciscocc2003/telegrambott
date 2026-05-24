import hashlib
import binascii
import logging
from Crypto.Cipher import AES
from Crypto.Random import get_random_bytes
from config.settings import ENCRYPTION_KEY

logger = logging.getLogger(__name__)

class CryptoService:
    """
    Servicio de cifrado AES-256-GCM para proteger los tokens de acceso en las URLs.
    """

    @staticmethod
    def _get_valid_key() -> bytes:
        """
        Asegura que la clave sea de 32 bytes (256 bits) usando SHA-256.
        Esto previene errores si el usuario pone una clave corta en el .env.
        """
        if not ENCRYPTION_KEY:
            logger.critical("❌ No se encontró ENCRYPTION_KEY en las variables de entorno.")
            raise ValueError("ENCRYPTION_KEY no configurada.")
        
        # Hash SHA-256 siempre devuelve 32 bytes
        return hashlib.sha256(ENCRYPTION_KEY.encode()).digest()

    @staticmethod
    def encrypt_payload(data: str) -> str:
        """
        Cifra un string usando AES-256-GCM.
        Retorna: iv + tag + ciphertext (todo concatenado en hex).
        """
        try:
            key = CryptoService._get_valid_key()
            iv = get_random_bytes(12) # GCM standard IV size (96 bits)
            
            cipher = AES.new(key, AES.MODE_GCM, nonce=iv)
            ciphertext, tag = cipher.encrypt_and_digest(data.encode('utf-8'))
            
            # Concatenamos todo para enviarlo en la URL
            # Estructura: IV (12) + TAG (16) + CIPHERTEXT (N)
            return binascii.hexlify(iv + tag + ciphertext).decode('utf-8')
        except Exception as e:
            logger.error(f"Error al cifrar payload: {e}")
            raise e

    @staticmethod
    def decrypt_payload(encrypted_hex: str) -> str:
        """
        Descifra un payload hexadecimal. Útil para debugging o si el bot necesita leerlo.
        (Nota: El bot normalmente solo genera, la web descifra, pero es bueno tenerlo).
        """
        try:
            key = CryptoService._get_valid_key()
            data = binascii.unhexlify(encrypted_hex)
            
            iv = data[:12]
            tag = data[12:28]
            ciphertext = data[28:]
            
            cipher = AES.new(key, AES.MODE_GCM, nonce=iv)
            decrypted_data = cipher.decrypt_and_verify(ciphertext, tag)
            
            return decrypted_data.decode('utf-8')
        except Exception as e:
            logger.error(f"Error al descifrar payload: {e}")
            return None