"""Skip guard for tests that need systemd-creds to really seal a secret.

On an appliance (and on any host with a usable systemd-creds) the network-share
login sealing in hifi_backup round-trips. On a CI runner there is no TPM and no
interactive polkit auth, so `systemd-creds encrypt --with-key=auto` returns
io.systemd.InteractiveAuthenticationRequired and seal_login() raises
LoginUnreadable. seal_plain_logins() then deliberately keeps the clear text
(see test_a_login_that_cannot_be_sealed_is_kept), which is the safe product
behaviour but makes every "the secret is sealed / never in the clear" assertion
fail for a reason that has nothing to do with the code under test.

Guard those assertions with @requires_sealing so they run on a device and skip
cleanly where sealing is impossible. The negative-path tests (a seal that must
be refused or must fail to open) are NOT guarded: they pass either way.
"""
import os
import tempfile
import unittest

import hifi_backup as hb


def _can_seal():
    """True only if a login actually round-trips through systemd-creds here."""
    saved = hb.LOGIN_KEY_FILE
    try:
        with tempfile.TemporaryDirectory() as d:
            hb.LOGIN_KEY_FILE = os.path.join(d, "credential.secret")
            try:
                return hb.open_login(hb.seal_login("probe", "probe")) == ("probe", "probe")
            except Exception:
                return False
    finally:
        hb.LOGIN_KEY_FILE = saved


SEALING_AVAILABLE = _can_seal()

requires_sealing = unittest.skipUnless(
    SEALING_AVAILABLE,
    "systemd-creds cannot seal here (no TPM / non-interactive runner)",
)
