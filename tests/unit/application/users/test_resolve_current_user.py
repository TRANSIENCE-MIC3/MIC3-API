"""Check application decisions. The database suite owns atomicity and real races."""
from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from mic3_api.application.authentication import ValidatedIdentity
from mic3_api.application.users import (
    IdentityAlreadyAssignedError, InactiveUserError, InitialRoleNotFoundError,
    ResolveCurrentUser, UserAccount, UserProfileUpdates, UserProvisioningConfigurationError,
)


IDENTITY = ValidatedIdentity("https://issuer.example/realms/mic3", "Case-Sensitive-Subject",
                             "member@example.org", "Member Name")
ACCOUNT = UserAccount(id=uuid4(), email=IDENTITY.email, display_name=IDENTITY.display_name,
                      is_active=True, roles=frozenset({"z-role", "member"}))


@pytest.fixture
def uow():
    unit = Mock()
    unit.transaction.side_effect = nullcontext
    unit.users.find_by_identity.return_value = ACCOUNT
    return unit


def test_updates_only_changed_claims_and_sorts_roles(uow):
    identity = replace(IDENTITY, email="new@example.org", display_name=None)
    uow.users.update_profile.return_value = replace(ACCOUNT, email=identity.email)
    user = ResolveCurrentUser(uow).execute(identity)
    uow.users.update_profile.assert_called_once_with(ACCOUNT, UserProfileUpdates(identity.email, None))
    assert user.roles == ("member", "z-role")
    assert user.email == identity.email and user.display_name == ACCOUNT.display_name


def test_unchanged_profile_needs_no_write(uow):
    ResolveCurrentUser(uow).execute(IDENTITY)
    uow.users.find_by_identity.assert_called_once_with(IDENTITY.issuer, IDENTITY.subject)
    uow.users.update_profile.assert_not_called()


def test_inactive_user_is_never_updated(uow):
    uow.users.find_by_identity.return_value = replace(ACCOUNT, is_active=False, email=None)
    with pytest.raises(InactiveUserError):
        ResolveCurrentUser(uow).execute(IDENTITY)
    uow.users.update_profile.assert_not_called()


def test_missing_member_role_becomes_configuration_error(uow):
    uow.users.find_by_identity.return_value = None
    uow.users.create_with_identity_and_role.side_effect = InitialRoleNotFoundError("member")
    with pytest.raises(UserProvisioningConfigurationError):
        ResolveCurrentUser(uow).execute(IDENTITY)
    uow.users.create_with_identity_and_role.assert_called_once_with(IDENTITY, "member")


def test_lost_race_reloads_winner_in_new_transaction(uow):
    uow.users.find_by_identity.side_effect = [None, ACCOUNT]
    uow.users.create_with_identity_and_role.side_effect = IdentityAlreadyAssignedError
    assert ResolveCurrentUser(uow).execute(IDENTITY).id == ACCOUNT.id
    assert uow.transaction.call_count == 2
