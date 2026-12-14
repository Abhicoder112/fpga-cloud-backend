import pytest
from pydantic import ValidationError


def test_defaults_and_derived_values(make_settings):
    s = make_settings(cors_origins="http://localhost:3000, https://app.example.com")
    assert s.jwks_url == "https://abcdefghijkl.supabase.co/auth/v1/.well-known/jwks.json"
    assert s.jwt_issuer == "https://abcdefghijkl.supabase.co/auth/v1"
    assert s.allowed_algorithms == ("ES256", "RS256")
    assert s.cors_origin_list == ["http://localhost:3000", "https://app.example.com"]
    assert s.supabase_jwt_audience == "authenticated"
    assert s.command_lease_seconds == 60 and s.command_max_attempts == 3


def test_trailing_slash_is_removed_from_supabase_url(make_settings):
    assert make_settings(supabase_url="https://abcdefghijkl.supabase.co/").supabase_url == "https://abcdefghijkl.supabase.co"


def test_secrets_are_masked_in_repr(make_settings):
    s = make_settings()
    assert "pw@" not in repr(s) and "pw@" not in str(s)


def test_production_requires_https_supabase_url(make_settings):
    with pytest.raises(ValidationError):
        make_settings(app_env="production", supabase_url="http://abcdefghijkl.supabase.co")
    make_settings(app_env="local", supabase_url="http://localhost:54321")


def test_production_rejects_privileged_flag_and_disabled_ssl(make_settings):
    with pytest.raises(ValidationError):
        make_settings(app_env="production", allow_privileged_db_role=True)
    with pytest.raises(ValidationError):
        make_settings(app_env="production", database_ssl_mode="disable")
    make_settings(app_env="local", database_ssl_mode="disable", allow_privileged_db_role=True)


@pytest.mark.parametrize("value", ["none", "HS512", "ES256,none", "rs256", ""])
def test_unsupported_algorithms_are_rejected(make_settings, value):
    with pytest.raises(ValidationError):
        make_settings(jwt_allowed_algorithms=value)


def test_hs256_requires_a_long_secret(make_settings):
    with pytest.raises(ValidationError):
        make_settings(jwt_allowed_algorithms="HS256")
    with pytest.raises(ValidationError):
        make_settings(jwt_allowed_algorithms="HS256", supabase_jwt_secret="short")
    s = make_settings(jwt_allowed_algorithms="ES256,HS256", supabase_jwt_secret="x" * 32)
    assert s.allowed_algorithms == ("ES256", "HS256")


def test_empty_optional_values_become_none(make_settings):
    s = make_settings(supabase_jwt_secret="", supabase_jwks_url="", database_ssl_root_cert="")
    assert s.supabase_jwt_secret is None and s.supabase_jwks_url is None and s.database_ssl_root_cert is None


def test_cors_rules(make_settings):
    with pytest.raises(ValidationError):
        make_settings(app_env="production", cors_origins="*")
    with pytest.raises(ValidationError):
        make_settings(cors_origins="https://app.example.com/path")
    with pytest.raises(ValidationError):
        make_settings(cors_origins="https://app.example.com/")
    assert make_settings(app_env="local", cors_origins="*").cors_origin_list == ["*"]


def test_database_url_must_use_asyncpg(make_settings):
    with pytest.raises(ValidationError):
        make_settings(database_url="postgresql://u:p@localhost/db")


def test_numeric_bounds(make_settings):
    for field, value in [("max_request_body_bytes", 10), ("command_max_attempts", 0), ("command_lease_seconds", 1)]:
        with pytest.raises(ValidationError):
            make_settings(**{field: value})
