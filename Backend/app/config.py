"""Shared configuration for the API and worker."""
import os
from pathlib import Path

from dotenv import dotenv_values


def load_config():
    return {**dotenv_values(Path(__file__).resolve().parent.parent / ".env"), **os.environ}
