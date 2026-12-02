from typing import Any

import pytest

from grunt.auth.doctypes.User.user import User


@pytest.mark.asyncio
async def test_user_controller_full_name_and_validation(ctx):
    """full_name is built from name parts; first/last name are required."""
    user = User(
        email="test@example.com", first_name="Іван", last_name="Іванов", middle_name="Іванович"
    )

    await user.before_save()
    assert user.full_name == "Іванов Іван Іванович"

    user.middle_name = ""
    await user.before_save()
    assert user.full_name == "Іванов Іван"

    # Required name fields are enforced by validate()
    row: dict[str, Any] = {"email": "test@example.com"}  # no names: validate() refuses it
    bare = User(**row)
    with pytest.raises(ValueError, match="Ім'я є обов'язковим"):
        await bare.validate()

    bare.first_name = "Іван"
    with pytest.raises(ValueError, match="Прізвище є обов'язковим"):
        await bare.validate()

    bare.last_name = "Іванов"
    bare.email = " Test@Example.COM "
    await bare.validate()  # should not raise
    assert bare.email == "test@example.com"  # one account per address, any case
