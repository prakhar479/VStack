import api


def test_api_exports_are_available() -> None:
    expected = {
        "SystemManager",
        "managed_system",
        "create_manager",
        "get_metadata_app",
        "get_dashboard_app",
        "run_client",
        "run_client_async",
        "upload_video",
    }

    assert expected.issubset(set(api.__all__))
    assert callable(api.create_manager)
    assert callable(api.run_client)
    assert callable(api.upload_video)


def test_create_manager_returns_system_manager(tmp_path) -> None:
    manager = api.create_manager(project_dir=tmp_path)
    assert manager.project_dir == tmp_path


def test_package_export_lists_exist() -> None:
    import client
    import dashboard
    import meta_engine
    import metadata
    import uploader

    assert "run_client" in client.__all__
    assert "app" in metadata.__all__
    assert "SystemCollector" in dashboard.__all__
    assert "run_observer" in meta_engine.__all__
    assert "upload_video" in uploader.__all__
