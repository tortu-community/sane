# SPDX-License-Identifier: Apache-2.0
"""Users: profile fields, soft delete, and the export and "delete my data".

The ``users`` table itself lives in :mod:`sane_core.auth.models`; this package
holds what a user changes about themselves, what to call them
(:mod:`sane_core.users.names`), how an account is closed, and the
registry (:mod:`sane_core.users.data`) through which Sane and each app say
which rows belong to a user.
"""

from __future__ import annotations

from sane_core.users.data import (
    EraseResult,
    UserDataRegistrationError,
    UserDataRegistry,
    UserDataSource,
    erase_user_data,
    export_user_data,
    get_user_data_registry,
    register_user_data,
    register_user_table,
    reset_user_data_registry,
    table_source,
)
from sane_core.users.languages import (
    SUPPORTED_LANGUAGES,
    UnsupportedLanguageError,
    normalize_language_tag,
)
from sane_core.users.names import USERNAME_MAX, clean_username, label_of, user_label
from sane_core.users.service import UNSET, delete_my_data, soft_delete_user, update_profile

__all__ = [
    "SUPPORTED_LANGUAGES",
    "UNSET",
    "USERNAME_MAX",
    "EraseResult",
    "UnsupportedLanguageError",
    "UserDataRegistrationError",
    "UserDataRegistry",
    "UserDataSource",
    "clean_username",
    "delete_my_data",
    "erase_user_data",
    "export_user_data",
    "get_user_data_registry",
    "label_of",
    "normalize_language_tag",
    "register_user_data",
    "register_user_table",
    "reset_user_data_registry",
    "soft_delete_user",
    "table_source",
    "update_profile",
    "user_label",
]
