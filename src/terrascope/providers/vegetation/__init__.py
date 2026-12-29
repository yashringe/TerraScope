"""Vegetation index of the German states from satellite images."""

from terrascope.providers.vegetation.products import AQUA, PRODUCTS, SUOMI_NPP
from terrascope.providers.vegetation.provider import HOST, VegetationProvider

__all__ = ["AQUA", "HOST", "PRODUCTS", "SUOMI_NPP", "VegetationProvider"]
