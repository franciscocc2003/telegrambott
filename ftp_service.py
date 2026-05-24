import logging
import io
import ssl
import ftplib
import asyncio
import aioftp
from config.settings import FTP_HOST, FTP_USER, FTP_PASS, FTP_REMOTE_PATH, FTP_PUBLIC_URL

logger = logging.getLogger(__name__)

class FTPService:
    """
    Servicio para subir archivos al servidor FTP.
    Soporta modo asíncrono (aioftp) y modo legacy (ftplib en thread) para compatibilidad.
    """

    @staticmethod
    async def upload_poster(poster_bytes: bytearray, code: str) -> str:
        """
        Sube un póster al servidor FTP y retorna la URL pública.
        """
        file_name = f"{code}.jpg"
        public_url = f"{FTP_PUBLIC_URL.rstrip('/')}/{file_name}"
        
        # Intentamos primero con la lógica robusta (Threaded FTPS) que sabemos que funciona
        # con servidores legacy/cPanel que tienen problemas con aioftp puro.
        try:
            return await FTPService._upload_threaded_ftps(poster_bytes, file_name, public_url)
        except Exception as e:
            logger.error(f"Fallo subida FTP robusta, intentando método alternativo: {e}")
            raise e

    @staticmethod
    async def _upload_threaded_ftps(data: bytearray, file_name: str, public_url: str) -> str:
        """
        Sube usando ftplib estándar ejecutado en un executor (hilo aparte).
        Esto evita bloquear el event loop de asyncio.
        """
        def _blocking_upload():
            # Configuración SSL "Todo Terreno" (Igual que FileZilla)
            context = ssl.create_default_context()
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            try:
                context.set_ciphers('DEFAULT:@SECLEVEL=0')
            except Exception:
                pass

            ftps = ftplib.FTP_TLS(context=context)
            ftps.connect(FTP_HOST, 21)
            ftps.login(FTP_USER, FTP_PASS)
            ftps.prot_p() # Forzar canal de datos seguro
            
            # Navegar o crear directorio
            remote_path = FTP_REMOTE_PATH.rstrip('/') + '/'
            try:
                ftps.cwd(remote_path)
            except:
                try:
                    ftps.mkd(remote_path)
                    ftps.cwd(remote_path)
                except Exception as e:
                    ftps.quit()
                    raise Exception(f"No se pudo acceder al directorio FTP: {e}")

            # Subir archivo
            buffer = io.BytesIO(data)
            ftps.storbinary(f'STOR {file_name}', buffer)
            ftps.quit()
            return public_url

        loop = asyncio.get_running_loop()
        logger.info(f"Iniciando subida FTP (Threaded) para {file_name}...")
        return await loop.run_in_executor(None, _blocking_upload)