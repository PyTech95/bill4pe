import os

from core.config import load_env_file


def test_env_file_fills_empty_inherited_values_only(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("B4P_T_EMPTY=from-file\nB4P_T_SET=from-file\nB4P_T_NEW=from-file\nB4P_T_BLANK=\n")
    monkeypatch.setenv("B4P_T_EMPTY", "")
    monkeypatch.setenv("B4P_T_SET", "from-process")
    monkeypatch.delenv("B4P_T_NEW", raising=False)
    monkeypatch.setenv("B4P_T_BLANK", "")
    try:
        load_env_file(env)
        assert os.environ["B4P_T_EMPTY"] == "from-file"
        assert os.environ["B4P_T_SET"] == "from-process"
        assert os.environ["B4P_T_NEW"] == "from-file"
        assert os.environ["B4P_T_BLANK"] == ""
    finally:
        os.environ.pop("B4P_T_NEW", None)
