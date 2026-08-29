"""Tests for SearchFileContentTool."""

from __future__ import annotations

import pytest
from pathlib import Path
from bolt.assistant import Bolt
from bolt.types import Capability


def test_file_content_search_finds_text(tmp_path, monkeypatch):
    # Create test text files
    file1 = tmp_path / "hello.txt"
    file1.write_text("Hello world! This is a test file containing a secret_key.", encoding="utf-8")
    
    file2 = tmp_path / "todo.md"
    file2.write_text("# TODO list\n- [ ] Fix the clipboard bug\n- [ ] Add content search", encoding="utf-8")
    
    # Create a subfolder with skips
    skip_dir = tmp_path / "node_modules"
    skip_dir.mkdir()
    skipped_file = skip_dir / "index.js"
    skipped_file.write_text("This contains a secret_key but should be skipped.", encoding="utf-8")

    # Initialize Bolt
    b = Bolt(use_llm=False)
    
    # Mock default search roots to point only to our tmp_path to keep it fast
    monkeypatch.setattr(
        "bolt.tools.file_content.default_search_roots",
        lambda root=None: [tmp_path]
    )

    try:
        # Search for secret_key
        r = b.handle("search inside files for 'secret_key'")
        assert r.success
        assert len(r.outcomes[0].result.data["items"]) == 1
        assert r.outcomes[0].result.data["items"][0]["name"] == "hello.txt"
        assert "secret_key" in r.outcomes[0].result.data["items"][0]["snippet"]

        # Search for TODO
        r2 = b.handle("find files containing 'TODO'")
        assert r2.success
        assert len(r2.outcomes[0].result.data["items"]) == 1
        assert r2.outcomes[0].result.data["items"][0]["name"] == "todo.md"
        assert "TODO" in r2.outcomes[0].result.data["items"][0]["snippet"]
        
        # Search for non-existent text
        r3 = b.handle("search in files for 'not_present_anywhere'")
        assert r3.success
        assert len(r3.outcomes[0].result.data["items"]) == 0
    finally:
        b.shutdown()
