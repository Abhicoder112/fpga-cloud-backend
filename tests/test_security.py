import re

from app.core import security


def test_generated_credential_has_expected_shape():
    cred = security.generate_device_credential()
    assert re.fullmatch(r"dc_[A-Za-z0-9_-]{43}", cred)
    assert security.is_well_formed_credential(cred)


def test_credentials_are_unique():
    assert len({security.generate_device_credential() for _ in range(200)}) == 200


def test_hash_is_sha256_hex_and_deterministic():
    cred = security.generate_device_credential()
    digest = security.hash_device_credential(cred)
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    assert digest == security.hash_device_credential(cred)
    assert digest != security.hash_device_credential(cred + "x")
    assert cred not in digest


def test_known_sha256_vector():
    # SHA-256("abc")
    assert (
        security.hash_device_credential("abc")
        == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


def test_extract_credential_accepts_device_scheme_case_insensitively():
    cred = security.generate_device_credential()
    assert security.extract_device_credential(f"Device {cred}") == cred
    assert security.extract_device_credential(f"device {cred}") == cred
    assert security.extract_device_credential(f"  Device   {cred}  ") == cred


def test_extract_credential_rejects_everything_else():
    cred = security.generate_device_credential()
    bad = [
        None,
        "",
        "Bearer " + cred,
        "Device",
        "Device ",
        cred,
        "Device dc_short",
        "Device " + cred + "extra",
        "Device " + cred + " second",
        "Device dc_" + "!" * 43,
        "Device " + "x" * 500,
        "Device " + cred + "\n",  # trailing newline is stripped, but embedded ones are not
    ]
    results = [security.extract_device_credential(h) for h in bad[:-1]]
    assert all(r is None for r in results), results
    # A trailing newline is just whitespace around a valid header.
    assert security.extract_device_credential(bad[-1]) == cred
    assert security.extract_device_credential("Device " + cred[:20] + "\n" + cred[20:]) is None


def test_hashes_equal():
    h = security.hash_device_credential("abc")
    assert security.hashes_equal(h, h)
    assert not security.hashes_equal(h, security.hash_device_credential("abd"))
    assert not security.hashes_equal(h, h.upper())
    assert not security.hashes_equal(h, "short")
    assert not security.hashes_equal("", "")


def test_public_ids_equal():
    assert security.public_ids_equal("DEV-000001", "DEV-000001")
    assert not security.public_ids_equal("DEV-000001", "DEV-000002")
    assert not security.public_ids_equal("DEV-000001", "dev-000001")


def test_request_ids_are_unique_uuids():
    a, b = security.new_request_id(), security.new_request_id()
    assert a != b and re.fullmatch(r"[0-9a-f-]{36}", a)
