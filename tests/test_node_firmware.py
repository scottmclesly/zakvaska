"""The firmware bundle: read only when whole, and never one that would
write over what a node has stored."""

from __future__ import annotations

import hashlib
import json

import pytest

from app.services import node_firmware
from tests.node_fakes import make_bundle


@pytest.fixture
def bundles(tmp_path, monkeypatch):
    monkeypatch.setattr(node_firmware, "BUNDLE_DIR", tmp_path)
    return tmp_path


def rewrite(directory, change) -> None:
    path = directory / "manifest.json"
    manifest = json.loads(path.read_text())
    change(manifest)
    path.write_text(json.dumps(manifest))


class TestLoading:
    def test_reads_a_whole_bundle(self, bundles):
        directory = make_bundle(bundles)
        found = node_firmware.bundle("counter-node", "esp32s3")
        app = (directory / "firmware.bin").read_bytes()
        assert found is not None
        assert (found.node, found.chip, found.version) == ("counter-node", "esp32s3", "0.5.0")
        assert found.app_path == directory / "firmware.bin"
        assert found.app_size == len(app)
        assert found.app_sha256 == hashlib.sha256(app).hexdigest()
        assert found.flash_args == [
            (0x0, directory / "bootloader.bin"), (0x8000, directory / "partitions.bin"),
            (0xE000, directory / "boot_app0.bin"), (0x10000, directory / "firmware.bin"),
        ]
        assert (found.flash_size, found.flash_mode, found.flash_freq) == ("4MB", "dio", "80m")

    def test_the_c5_bootloader_sits_where_its_manifest_says(self, bundles):
        make_bundle(bundles, chip="esp32c5", bootloader_at=0x2000)
        assert node_firmware.bundle("counter-node", "esp32c5").flash_args[0][0] == 0x2000

    def test_no_bundle_is_none(self, bundles):
        assert node_firmware.bundle("counter-node", "esp32s3") is None
        assert node_firmware.chips("counter-node") == []

    def test_no_bundle_directory_at_all(self, tmp_path, monkeypatch):
        monkeypatch.setattr(node_firmware, "BUNDLE_DIR", tmp_path / "not-there")
        assert node_firmware.bundle("counter-node", "esp32s3") is None
        assert node_firmware.chips("counter-node") == []

    @pytest.mark.parametrize("node,chip", [("../counter-node", "esp32s3"), ("counter-node", ".."),
                                            ("", "esp32s3"), ("counter-node", "esp32s3/..")])
    def test_names_cannot_climb_out(self, bundles, node, chip):
        make_bundle(bundles)
        assert node_firmware.bundle(node, chip) is None

    def test_chips_lists_only_the_sound_ones(self, bundles):
        make_bundle(bundles)
        make_bundle(bundles, chip="esp32c5", bootloader_at=0x2000)
        broken = make_bundle(bundles, chip="esp32c6")
        (broken / "firmware.bin").write_bytes(b"not it")
        (bundles / "counter-node" / "README.txt").write_text("not a chip")
        assert node_firmware.chips("counter-node") == ["esp32c5", "esp32s3"]


class TestTampering:
    @pytest.mark.parametrize("name", ["bootloader.bin", "partitions.bin", "boot_app0.bin", "firmware.bin"])
    def test_a_changed_byte_in_any_file(self, bundles, name):
        directory = make_bundle(bundles)
        data = bytearray((directory / name).read_bytes())
        data[len(data) // 2] ^= 0x01
        (directory / name).write_bytes(bytes(data))
        assert node_firmware.bundle("counter-node", "esp32s3") is None

    def test_a_file_cut_short(self, bundles):
        directory = make_bundle(bundles)
        data = (directory / "firmware.bin").read_bytes()
        (directory / "firmware.bin").write_bytes(data[:-1])
        assert node_firmware.bundle("counter-node", "esp32s3") is None

    def test_a_missing_file(self, bundles):
        directory = make_bundle(bundles)
        (directory / "boot_app0.bin").unlink()
        assert node_firmware.bundle("counter-node", "esp32s3") is None

    def test_a_manifest_that_is_not_json(self, bundles):
        directory = make_bundle(bundles)
        (directory / "manifest.json").write_text("{")
        assert node_firmware.bundle("counter-node", "esp32s3") is None

    def test_a_manifest_for_another_chip(self, bundles):
        directory = make_bundle(bundles)
        rewrite(directory, lambda m: m.update(chip="esp32c5"))
        assert node_firmware.bundle("counter-node", "esp32s3") is None

    def test_an_app_entry_that_disagrees(self, bundles):
        directory = make_bundle(bundles)
        rewrite(directory, lambda m: m["app"].update(sha256="0" * 64))
        assert node_firmware.bundle("counter-node", "esp32s3") is None

    def test_a_file_name_that_points_elsewhere(self, bundles):
        directory = make_bundle(bundles)
        (bundles / "elsewhere.bin").write_bytes(b"x")
        rewrite(directory, lambda m: m["files"][0].update(
            name="../../elsewhere.bin", size=1, sha256=hashlib.sha256(b"x").hexdigest()))
        with pytest.raises(ValueError, match="bad file name"):
            node_firmware.read_manifest(directory, "counter-node", "esp32s3")

    @pytest.mark.parametrize("offset", ["0x9000", "0xa000", "0xdfff", "0x8800"])
    def test_nothing_may_be_written_over_the_stored_networks(self, bundles, offset):
        directory = make_bundle(bundles)
        # partitions.bin is 3072 bytes: from 0x8800 it runs into NVS at 0x9000.
        rewrite(directory, lambda m: m["files"][1].update(offset=offset))
        with pytest.raises(ValueError, match="stored networks"):
            node_firmware.read_manifest(directory, "counter-node", "esp32s3")
        assert node_firmware.bundle("counter-node", "esp32s3") is None

    def test_overlapping_files(self, bundles):
        directory = make_bundle(bundles)
        rewrite(directory, lambda m: m["files"][2].update(offset="0x10000"))
        with pytest.raises(ValueError, match="overlap"):
            node_firmware.read_manifest(directory, "counter-node", "esp32s3")

    def test_an_image_past_the_end_of_the_flash(self, bundles):
        directory = make_bundle(bundles)
        rewrite(directory, lambda m: m["files"][3].update(offset="0x3ffff0"))
        with pytest.raises(ValueError, match="does not fit"):
            node_firmware.read_manifest(directory, "counter-node", "esp32s3")

    @pytest.mark.parametrize("field,value", [("flash_mode", "fast"), ("flash_size", "4"),
                                              ("flash_freq", "--erase-all"), ("version", "new")])
    def test_settings_that_are_not_settings(self, bundles, field, value):
        directory = make_bundle(bundles)
        rewrite(directory, lambda m: m.update({field: value}))
        assert node_firmware.bundle("counter-node", "esp32s3") is None


class TestIsNewer:
    @pytest.mark.parametrize("ours,theirs", [
        ("0.5.0", "0.4.2"), ("0.5.1", "0.5.0"), ("0.10.0", "0.9.9"), ("1.0", "0.99.99"),
        ("0.5.0.1", "0.5.0"), ("0.5.1", "0.5.0-dev"),
    ])
    def test_newer(self, ours, theirs):
        assert node_firmware.is_newer(ours, theirs) is True

    @pytest.mark.parametrize("ours,theirs", [
        ("0.5.0", "0.5.0"), ("0.5", "0.5.0"), ("0.4.2", "0.5.0"), ("0.9.9", "0.10.0"),
        ("0.5.0", ""), ("0.5.0", "unknown"), ("", "0.4.2"), ("0.5.0", None),
    ])
    def test_not_newer(self, ours, theirs):
        assert node_firmware.is_newer(ours, theirs) is False
