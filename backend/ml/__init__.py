"""Trained models on the desk: XGBoost inside QUANT, an LSTM for TECH, and a reinforcement-learning
agent that sets COS's blend weights. See registry.py for how they are trained, stored and served."""
from .registry import MODELS, KINDS, default_on  # noqa: F401
