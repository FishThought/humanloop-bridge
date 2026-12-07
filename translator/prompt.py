from pathlib import Path
from distiller.signals import wire,digest
from .schema import RULES

REVISION='translator-v1.2.1'


def system_text():
    return (Path(__file__).with_name('system-prompt.txt').read_text(encoding='utf-8')+'\ncontract='+wire(RULES))


def prompt_hash():return digest(system_text())
