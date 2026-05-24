import logging
import sys

def setup_logger():
    """
    Configura el sistema de logging global de la aplicación.
    Debe ser llamado una sola vez al iniciar la aplicación (en main.py).
    """
    logging.basicConfig(
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        level=logging.INFO,
        handlers=[
            logging.StreamHandler(sys.stdout)
        ]
    )

    # Opcional: Reducir el ruido de librerías externas que suelen llenar la consola
    # logging.getLogger("httpx").setLevel(logging.WARNING)
    # logging.getLogger("apscheduler").setLevel(logging.WARNING)

def get_logger(name: str) -> logging.Logger:
    """
    Obtiene una instancia de logger para un módulo específico.
    
    Uso recomendado en cada archivo:
    from utils.logger import get_logger
    logger = get_logger(__name__)
    """
    return logging.getLogger(name)