import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

import main


class _Connection:
    def __init__(self, user):
        self.user = user

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def fetchrow(self, _query, _email):
        return self.user


class _Pool:
    def __init__(self, user):
        self.user = user

    def acquire(self):
        return _Connection(self.user)


class GetCurrentUserTests(unittest.IsolatedAsyncioTestCase):
    async def test_non_jwt_token_is_rejected_without_500(self):
        result = await main.get_user_from_token("not-a-jwt")
        self.assertIsNone(result)

    async def test_authorized_user_is_loaded_from_current_database_state(self):
        user = {"id": 7, "email": "user@example.com", "isAuthorized": True}
        with (
            patch.object(
                main,
                "get_user_from_token",
                new=AsyncMock(return_value={"sub": "user@example.com"}),
            ),
            patch.object(main, "get_pool", new=AsyncMock(return_value=_Pool(user))),
        ):
            result = await main.get_current_user("token")

        self.assertEqual(
            result, {"id": "7", "email": "user@example.com"}
        )

    async def test_deauthorized_user_is_rejected_even_with_valid_jwt(self):
        user = {"id": 7, "email": "user@example.com", "isAuthorized": False}
        with (
            patch.object(
                main,
                "get_user_from_token",
                new=AsyncMock(return_value={"sub": "user@example.com"}),
            ),
            patch.object(main, "get_pool", new=AsyncMock(return_value=_Pool(user))),
        ):
            with self.assertRaises(HTTPException) as raised:
                await main.get_current_user("token")

        self.assertEqual(raised.exception.status_code, 403)

