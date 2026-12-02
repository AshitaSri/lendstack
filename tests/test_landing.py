"""The real landing zone (RustFS / S3): save, read back, list, and missing files."""


def test_save_and_read_back_json(s3_landing):
    s3_landing.put_json("fred/DGS10/fetched=2026-12-02.json", {"observations": [{"value": "4.1"}]})
    assert s3_landing.get_json("fred/DGS10/fetched=2026-12-02.json") == {
        "observations": [{"value": "4.1"}]
    }


def test_a_missing_file_reads_as_none(s3_landing):
    assert s3_landing.get_json("fred/_state.json") is None


def test_list_files_by_folder(s3_landing):
    for key in ["fred/A/1.json", "fred/A/2.json", "fred/B/1.json"]:
        s3_landing.put_json(key, {})
    assert s3_landing.list_keys("fred/A/") == ["fred/A/1.json", "fred/A/2.json"]
