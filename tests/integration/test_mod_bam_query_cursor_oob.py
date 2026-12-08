"""Spec for the modified-base query cursor.

These tests fail while src/mod_bam.c reads sequence, quality, or base
modifications at a query offset past the stored read length. They pass once
that read is rejected before any of those accesses.

A mapped BAM record whose CIGAR consumes query bases and whose SEQ length is
0 is accepted by htslib 1.19 (bam_read1 only rejects that mismatch when
l_qseq > 0) and by goliath-extractor --mod-bam. The cursor then walks off
the stored read.

Not covered here: the bisulfite cursor in src/bam_processing.c
(process_region_direct) and the read-level cursor in src/read_level.c
(read_level_accumulate). Those walks have the same missing length check but
are not the modified-base entry point.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_SRC = Path(__file__).with_name("mod_bam_query_cursor_fixture.c")
SRCS = [
    "src/main.c",
    "src/bam_processing.c",
    "src/mod_bam.c",
    "src/output_formats.c",
    "src/extraction_export.c",
    "src/utils.c",
    "src/read_level.c",
    "src/mhap.c",
    "src/cjson/cJSON.c",
]
GOOD_SHORT = 31  # 1-based position of the well-formed control call
POISON_POSITIONS = (1, 2, 3, 4, 5)  # 1-based, one per CIGAR shape
GOOD_LONG = 401
REF_SHORT = 64
REF_LONG = 512


def _stock_extractor() -> Path:
    for env_key in ("GOLIATH_EXTRACTOR_BIN", "METHYL_EXTRACTOR_BIN"):
        env = (os.environ.get(env_key) or "").strip()
        if env and Path(env).is_file():
            return Path(env)
    for candidate in (
        REPO_ROOT / "build" / "dynamic" / "x64" / "goliath-extractor",
        REPO_ROOT / "build" / "dynamic" / "arm64" / "goliath-extractor",
    ):
        if candidate.is_file():
            return candidate
    pytest.fail("build the extractor first: make dynamic")


def _compile_fixture(work: Path) -> Path:
    binary = work / "mod_bam_query_cursor_fixture"
    proc = subprocess.run(
        ["gcc", "-O2", "-o", str(binary), str(FIXTURE_SRC), "-lhts"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return binary


def _compile_asan_extractor(work: Path) -> Path:
    binary = work / "goliath-extractor-asan"
    cmd = [
        "gcc",
        "-g",
        "-O1",
        "-fsanitize=address",
        "-fno-omit-frame-pointer",
        "-Wall",
        "-Iinclude",
        "-Iinclude/cjson",
        "-I/usr/include/hdf5",
        "-I/usr/include/htslib",
        "-I/usr/include",
        "-o",
        str(binary),
        *[str(REPO_ROOT / src) for src in SRCS],
        "-lhts",
        "-lhdf5_serial",
        "-lhdf5_serial_hl",
        "-lpthread",
        "-lm",
    ]
    proc = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    return binary


def _write_reference(work: Path, length: int, adenine_positions: set[int]) -> Path:
    bases = ["N"] * length
    for pos in adenine_positions:
        bases[pos] = "A"
    fasta = work / "ref.fa"
    fasta.write_text(">chrQ\n" + "".join(bases) + "\n", encoding="utf-8")
    subprocess.run(["samtools", "faidx", str(fasta)], check=True)
    mapping = work / "chrom_mapping.json"
    mapping.write_text(
        '{"reference":"%s","chromosomes":[{"name":"chrQ","fasta":"chrQ","bam":"chrQ","extract":true}]}\n'
        % fasta,
        encoding="utf-8",
    )
    return mapping


def _make_bam(fixture: Path, work: Path, mode: str) -> Path:
    bam = work / f"{mode}.bam"
    proc = subprocess.run([str(fixture), str(bam), mode], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    return bam


def _extract(binary: Path, mapping: Path, bam: Path, out_dir: Path, asan: bool) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if asan:
        env["ASAN_OPTIONS"] = "detect_leaks=0:halt_on_error=1:abort_on_error=1"
    out_dir.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [
            str(binary),
            "--mod-bam",
            "--mod-contexts",
            "m6A",
            "-t",
            "1",
            "--chrom-parallel",
            "1",
            "-q",
            "30",
            "-p",
            "20",
            "-c",
            "4",
            "-f",
            "txt",
            "-z",
            "0",
            "-m",
            str(mapping),
            "-o",
            str(out_dir),
            str(bam),
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def _rows(out_dir: Path) -> dict[int, tuple[int, int]]:
    path = out_dir / "chrQ-m6A.txt"
    assert path.is_file(), f"missing {path}"
    rows: dict[int, tuple[int, int]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        pos_s, _strand, mc_s, uc_s, ctx, _tnc = line.split("\t")
        assert ctx == "m6A"
        rows[int(pos_s)] = (int(mc_s), int(uc_s))
    return rows


def test_well_formed_modbam_still_counts(tmp_path: Path) -> None:
    fixture = _compile_fixture(tmp_path)
    mapping = _write_reference(tmp_path, REF_SHORT, {GOOD_SHORT - 1})
    bam = _make_bam(fixture, tmp_path, "control")
    proc = _extract(_stock_extractor(), mapping, bam, tmp_path / "out", asan=False)
    assert proc.returncode == 0, proc.stderr
    assert _rows(tmp_path / "out") == {GOOD_SHORT: (4, 0)}


def test_empty_seq_cigar_ops_do_not_call_adjacent_bytes(tmp_path: Path) -> None:
    """Match, equal, diff, insertion, and soft clip must not call past l_qseq.

    Each bad read stores no sequence. The bytes immediately after the empty
    SEQ/QUAL are an auxiliary tag whose nibbles decode as A, and the reference
    base at that query offset is A. Four copies clear --min-cov 4. A cursor
    that reads those bytes writes uC at positions 1 through 5.
    """
    fixture = _compile_fixture(tmp_path)
    adenines = {0, 1, 2, 3, 4, GOOD_SHORT - 1}
    mapping = _write_reference(tmp_path, REF_SHORT, adenines)
    bam = _make_bam(fixture, tmp_path, "poison")
    proc = _extract(_stock_extractor(), mapping, bam, tmp_path / "out", asan=False)
    assert proc.returncode == 0, proc.stderr
    rows = _rows(tmp_path / "out")
    assert rows.get(GOOD_SHORT) == (4, 0)
    for pos in POISON_POSITIONS:
        assert pos not in rows, f"position {pos} was called from bytes past the read: {rows}"


def test_reverse_empty_seq_does_not_crash(tmp_path: Path) -> None:
    """A reverse read with l_qseq 0 must not be passed to bam_mods_at_qpos.

    The byte after the empty SEQ is T. htslib complements that to A on a
    reverse read and then walks an empty MM delta list. Four copies would
    also clear --min-cov if that byte were counted instead of crashing.
    """
    fixture = _compile_fixture(tmp_path)
    mapping = _write_reference(tmp_path, REF_SHORT, {0, GOOD_SHORT - 1})
    bam = _make_bam(fixture, tmp_path, "reverse")
    proc = _extract(_stock_extractor(), mapping, bam, tmp_path / "out", asan=False)
    assert proc.returncode == 0, proc.stderr[-2000:]
    rows = _rows(tmp_path / "out")
    assert rows.get(GOOD_SHORT) == (4, 0)
    assert 1 not in rows


@pytest.fixture(scope="module")
def asan_extractor(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _compile_asan_extractor(tmp_path_factory.mktemp("asan-build"))


@pytest.mark.parametrize("mode", ["long-m", "long-eq", "long-x", "long-s", "long-i"])
def test_long_cigar_does_not_read_past_allocation(tmp_path: Path, asan_extractor: Path, mode: str) -> None:
    """A query cursor that runs the length of the reference must stay inside the read.

    AddressSanitizer reports the overflow at the quality load. The reference
    base is N except for the well-formed control, so a bounded cursor writes
    only that control.
    """
    fixture = _compile_fixture(tmp_path)
    mapping = _write_reference(tmp_path, REF_LONG, {GOOD_LONG - 1})
    bam = _make_bam(fixture, tmp_path, mode)
    proc = _extract(asan_extractor, mapping, bam, tmp_path / "out", asan=True)
    combined = proc.stderr + proc.stdout
    assert proc.returncode == 0, combined[-4000:]
    assert "heap-buffer-overflow" not in combined
    assert "AddressSanitizer" not in combined
    assert _rows(tmp_path / "out") == {GOOD_LONG: (4, 0)}
