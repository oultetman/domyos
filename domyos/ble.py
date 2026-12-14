"""Fil d'execution dedie au Bluetooth : une boucle asyncio separee de l'interface."""
import asyncio
import threading
from concurrent.futures import Future


class BoucleBle(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, name="bluetooth")
        self.boucle = asyncio.new_event_loop()

    def run(self) -> None:
        asyncio.set_event_loop(self.boucle)
        self.boucle.run_forever()

    def soumettre(self, coroutine) -> Future:
        """Lance une coroutine dans le fil Bluetooth depuis l'interface."""
        return asyncio.run_coroutine_threadsafe(coroutine, self.boucle)
