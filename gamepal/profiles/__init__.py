"""Perfiles de juego declarativos."""

from gamepal.profiles.loader import LoadedProfile, ProfileError, ProfileStore, load_profile
from gamepal.profiles.model import GENERIC_PROFILE_ID, GameProfile

__all__ = ["GENERIC_PROFILE_ID", "GameProfile", "LoadedProfile", "ProfileError", "ProfileStore", "load_profile"]
