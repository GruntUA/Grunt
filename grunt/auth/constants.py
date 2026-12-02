"""Identity constants with no dependencies - importable from any layer."""

# The internal identity of `system_context()` (background tasks, hooks,
# migrations) - its ``User.name``. ``grunt.auth.doctypes.User.user.SYSTEM_USER``
# carries it.
SYSTEM_USER_ID = "system"

# Anonymous visitors of the public site (form submissions, uploads) act as this
# identity - the Guest role's permissions only (``User.user.guest_user()``).
GUEST_USER_ID = "guest"
