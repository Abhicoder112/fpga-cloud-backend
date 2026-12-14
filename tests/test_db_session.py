import ssl


def test_ssl_modes(make_settings):
    from app.db.session import build_connect_args

    assert build_connect_args(make_settings(database_ssl_mode="disable"))["ssl"] == "disable"
    assert build_connect_args(make_settings(database_ssl_mode="require"))["ssl"] == "require"
    ctx = build_connect_args(make_settings(database_ssl_mode="verify-full"))["ssl"]
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.check_hostname is True and ctx.verify_mode == ssl.CERT_REQUIRED


def test_prepared_statements_flag(make_settings):
    from app.db.session import build_connect_args

    normal = build_connect_args(make_settings())
    assert "statement_cache_size" not in normal

    pooled = build_connect_args(make_settings(database_disable_prepared_statements=True))
    assert pooled["statement_cache_size"] == 0
    assert pooled["prepared_statement_cache_size"] == 0
    first, second = pooled["prepared_statement_name_func"](), pooled["prepared_statement_name_func"]()
    assert first != second and first.startswith("__asyncpg_")
