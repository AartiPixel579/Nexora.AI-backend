"""Password rule added to Django's (decision 0029): besides at least 8 characters, not common,
not only digits and not like the email or name, a password needs an uppercase letter, a
lowercase letter, a number and a symbol."""

import re

from django.core.exceptions import ValidationError

RULES = (
    (r"[A-Z]", "one uppercase letter (A-Z)"),
    (r"[a-z]", "one lowercase letter (a-z)"),
    (r"[0-9]", "one number (0-9)"),
    (r"[^A-Za-z0-9]", "one symbol (for example ! @ # $ %)"),
)


class CharacterMixValidator:
    """Needs an uppercase letter, a lowercase letter, a number and a symbol."""

    def validate(self, password, user=None):
        missing = [text for pattern, text in RULES if not re.search(pattern, password or "")]
        if missing:
            raise ValidationError(
                "The password needs at least " + ", ".join(missing) + ".",
                code="password_character_mix",
            )

    def get_help_text(self):
        return "Your password needs an uppercase letter, a lowercase letter, a number and a symbol."
