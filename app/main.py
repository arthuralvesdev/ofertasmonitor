"""Ponto de entrada principal do OfertasMonitor."""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from typing import List

from app.bot import create_bot_dispatcher
from app.config import Settings
from app.db import Database
from app.monitor import TelegramMonitor
from app.processor import OfferProcessor


def configure_logging(level_name: str) -> None:
    """Configura formato limpo e padronizado de logs com stdout."""
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )


async def _run_monitor(monitor: TelegramMonitor, retry_delay: float = 5.0) -> None:
    logger = logging.getLogger(__name__)
    missing_session = False
    while True:
        if not monitor.is_session_ready():
            if not missing_session:
                logger.warning("Sessão MTProto ausente. Autentique com: python -m scripts.auth_telethon")
            missing_session = True
        else:
            missing_session = False
            try:
                try:
                    await monitor.start()
                    await monitor.run_until_disconnected()
                finally:
                    await monitor.stop()
            except Exception:
                logger.exception("Falha no monitor MTProto; reconectando em %s s", retry_delay)
            else:
                logger.warning("Monitor MTProto desconectado; reconectando em %s s", retry_delay)
        await asyncio.sleep(retry_delay)


async def main() -> None:
    """Função principal assíncrona que inicia todos os serviços em conjunto."""
    settings = Settings.load()
    configure_logging(settings.log_level)
    logger = logging.getLogger("app.main")

    logger.info("Iniciando OfertasMonitor...")

    # 1. Inicializa banco de dados SQLite com WAL
    db = Database(settings.database_path)
    await db.init_db()
    logger.info("Banco de dados pronto em: %s", settings.database_path)

    # 2. Inicializa o Bot do Telegram e Dispatcher
    bot, dp = create_bot_dispatcher(settings, db)
    logger.info("Bot do Telegram configurado para o admin ID: %s", settings.admin_telegram_user_id)

    # 3. Inicializa o Processador de ofertas e filas
    processor = OfferProcessor(settings, db, bot)

    # 4. Inicializa o Monitor Telethon (MTProto da conta)
    monitor = TelegramMonitor(settings, db)

    tasks: List[asyncio.Task] = []
    shutdown_event = asyncio.Event()

    def signal_handler() -> None:
        logger.info("Sinal de encerramento recebido. Desligando serviços com segurança...")
        shutdown_event.set()

    # Registra sinais do sistema operacional quando suportados
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, signal_handler)
        except NotImplementedError:
            # Em alguns ambientes Windows add_signal_handler pode não ser suportado
            pass

    async def run_bot() -> None:
        try:
            logger.info("Iniciando polling do bot privado...")
            await dp.start_polling(bot, handle_signals=False)
        except asyncio.CancelledError:
            pass
        finally:
            logger.info("Polling do bot encerrado.")

    async def run_processor() -> None:
        try:
            await processor.run_loop()
        except asyncio.CancelledError:
            pass

    bot_task = asyncio.create_task(run_bot(), name="bot_polling")
    processor_task = asyncio.create_task(run_processor(), name="processor_loop")
    monitor_task = asyncio.create_task(_run_monitor(monitor), name="telethon_monitor")
    tasks.extend([bot_task, processor_task, monitor_task])

    # Espera até o sinal de desligamento
    try:
        await shutdown_event.wait()
    except (KeyboardInterrupt, SystemExit):
        pass

    logger.info("Cancelando tarefas ativas...")
    processor.stop()
    for t in tasks:
        t.cancel()

    await asyncio.gather(*tasks, return_exceptions=True)
    await bot.session.close()
    logger.info("OfertasMonitor finalizado com sucesso.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        sys.exit(0)
