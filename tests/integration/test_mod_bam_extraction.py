"""Integration tests for GoliathExtractor --mod-bam native MM/ML extraction."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import h5py
import pysam
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _resolve_extractor_bin() -> Path:
    for env_key in ("GOLIATH_EXTRACTOR_BIN", "METHYL_EXTRACTOR_BIN"):
        env = (os.environ.get(env_key) or "").strip()
        if env:
            p = Path(env)
            if p.is_file():
                return p
    for candidate in (
        REPO_ROOT / "build" / "dynamic" / "x64" / "goliath-extractor",
        REPO_ROOT / "build" / "dynamic" / "arm64" / "goliath-extractor",
    ):
        if candidate.is_file():
            return candidate
    pytest.skip("GoliathExtractor binary not built")


def _complement(seq: str) -> str:
    return seq.translate(str.maketrans("ACGTacgt", "TGCAtgca"))


def _build_mm_tag(
    seq: str,
    reverse: bool,
    calls: list[tuple[str, str, int, list[tuple[int, int]]]],
) -> tuple[str, list[int]]:
    """Build (MM, ML) tags from genomic-forward positions matching read SEQ.

    Each entry in ``calls`` is ``(canonical_base, mod_code, mode_char_is_implicit, [(qpos, ml), ...])``
    where ``qpos`` is the 0-based index in the stored BAM SEQ (forward genomic orientation).
    """
    seq_len = len(seq)
    template_seq = _complement(seq[::-1]) if reverse else seq

    mm_parts: list[str] = []
    ml_vals: list[int] = []

    for canon_base, mod_code, is_implicit, qpos_mls in calls:
        target_by_tpos: dict[int, int] = {}
        for qpos, ml in qpos_mls:
            tpos = (seq_len - 1 - qpos) if reverse else qpos
            assert template_seq[tpos] == canon_base, (
                f"Expected template base {canon_base} at tpos={tpos}, got {template_seq[tpos]}"
            )
            target_by_tpos[tpos] = ml

        deltas: list[int] = []
        skipped = 0
        for tpos, base in enumerate(template_seq):
            if base != canon_base:
                continue
            if tpos in target_by_tpos:
                deltas.append(skipped)
                ml_vals.append(target_by_tpos[tpos])
                skipped = 0
            else:
                skipped += 1

        suffix = "." if is_implicit else "?"
        delta_str = ",".join(str(d) for d in deltas)
        if delta_str:
            mm_parts.append(f"{canon_base}+{mod_code}{suffix},{delta_str};")
        else:
            mm_parts.append(f"{canon_base}+{mod_code}{suffix};")

    return "".join(mm_parts), ml_vals


def _write_synthetic_bacterial_fixture(work: Path) -> dict[str, int]:
    """Create TST_BACT_CHR1 + TST_BACT_PLAS1 FASTA, chrom_mapping, and sorted indexed modBAM."""
    # Construct 200 bp chromosome containing:
    # - pos 1-based 21..24: GATC (Dam: A at 1-based 22 on '+', T at 1-based 23 on '-')
    # - pos 1-based 61..65: CCAGG (Dcm/m4C/5mC test: C at 1-based 62 on '+', G at 1-based 64 on '-')
    # - pos 1-based 101..106: GCACGT (asymmetric motif: A at 1-based 103 on '+' ONLY, T at 105 unmodified)
    chr1_list = list("T" * 10 + "G" * 10 + "TTTTTTTTTT" * 18)
    assert len(chr1_list) == 200
    chr1_list[20:24] = list("GATC")  # 0-based 20..23 -> 1-based 21..24
    chr1_list[60:65] = list("CCAGG")  # 0-based 60..64 -> 1-based 61..65
    chr1_list[100:106] = list("GCACGT")  # 0-based 100..105 -> 1-based 101..106
    chr1_list[140:145] = list("AAAAA")  # explicit-mode & ambiguous test A's at 1-based 141..145
    chr1_seq = "".join(chr1_list)

    plas1_list = list("TTTTTTTTTT" * 12)
    plas1_list[30:34] = list("GATC")  # 0-based 30..33 -> 1-based 31..34
    plas1_seq = "".join(plas1_list)

    fa_path = work / "bact.fa"
    fa_path.write_text(
        f">TST_BACT_CHR1\n{chr1_seq}\n>TST_BACT_PLAS1\n{plas1_seq}\n",
        encoding="utf-8",
        newline="\n",
    )
    pysam.faidx(str(fa_path))

    mapping = {
        "reference": str(fa_path),
        "chromosomes": [
            {"name": "TST_BACT_CHR1", "fasta": "TST_BACT_CHR1", "bam": "TST_BACT_CHR1", "extract": True},
            {"name": "TST_BACT_PLAS1", "fasta": "TST_BACT_PLAS1", "bam": "TST_BACT_PLAS1", "extract": True},
        ],
    }
    (work / "chrom_mapping.json").write_text(
        json.dumps(mapping, indent=2) + "\n", encoding="utf-8", newline="\n"
    )

    header = pysam.AlignmentHeader.from_dict(
        {
            "HD": {"VN": "1.6", "SO": "coordinate"},
            "SQ": [
                {"SN": "TST_BACT_CHR1", "LN": len(chr1_seq)},
                {"SN": "TST_BACT_PLAS1", "LN": len(plas1_seq)},
            ],
        }
    )

    unsorted_bam = work / "unsorted.bam"
    with pysam.AlignmentFile(unsorted_bam, "wb", header=header) as out_bam:
        # 1) Forward read covering GATC (1-based 21..24), CCAGG (61..65), and asymmetric GCACGT (101..106)
        #    - GATC A at 0-based 21 (1-based 22) -> m6A ML=245 (high)
        #    - GCACGT A at 0-based 102 (1-based 103) -> m6A ML=240 (high)
        #    - CCAGG C at 0-based 61 (1-based 62) -> MULTI-MOD: m4C ML=243 (~0.95) AND 5mC ML=5 (~0.02)
        #    - Implicit '.' mode for A+a, C+21839, C+m so other canonical bases count uC.
        r1_seq = chr1_seq[10:120]
        a21_q = 21 - 10
        a102_q = 102 - 10
        c61_q = 61 - 10
        mm1, ml1 = _build_mm_tag(
            r1_seq,
            reverse=False,
            calls=[
                ("A", "a", 1, [(a21_q, 245), (a102_q, 240)]),
                ("C", "21839", 1, [(c61_q, 243)]),
                ("C", "m", 1, [(c61_q, 5)]),
            ],
        )
        s1 = pysam.AlignedSegment(header)
        s1.query_name = "TST_READ_FWD_1"
        s1.flag = 0
        s1.reference_id = 0
        s1.reference_start = 10
        s1.mapping_quality = 60
        s1.cigarstring = f"{len(r1_seq)}M"
        s1.query_sequence = r1_seq
        s1.query_qualities = pysam.qualitystring_to_array("I" * len(r1_seq))
        s1.set_tag("MM", mm1)
        s1.set_tag("ML", ml1)
        out_bam.write(s1)

        # 2) Reverse read covering the same region (10..120), including 2H and 2S CIGAR ops to verify qpos walk
        #    - Reverse template A aligns to reference T at 0-based 22 (1-based 23 inside GATC '-' strand) -> m6A ML=242
        #    - Reverse template C aligns to reference G at 0-based 64 (1-based 65 inside CCAGG '-' strand) -> 5mC ML=240 (high), NO m4C
        #    - Reference T at 0-based 104 (inside GCACGT '-' strand) is UNMODIFIED -> uC via implicit '.' mode!
        r2_ref_slice = chr1_seq[10:120]
        r2_seq = "GG" + r2_ref_slice  # 2S soft-clip prefix
        t22_q = 2 + (22 - 10)
        g64_q = 2 + (64 - 10)
        mm2, ml2 = _build_mm_tag(
            r2_seq,
            reverse=True,
            calls=[
                ("A", "a", 1, [(t22_q, 242)]),
                ("C", "m", 1, [(g64_q, 240)]),
            ],
        )
        s2 = pysam.AlignedSegment(header)
        s2.query_name = "TST_READ_REV_1"
        s2.flag = 16  # BAM_FREVERSE
        s2.reference_id = 0
        s2.reference_start = 10
        s2.mapping_quality = 55
        s2.cigarstring = f"3H2S{len(r2_ref_slice)}M"
        s2.query_sequence = r2_seq
        s2.query_qualities = pysam.qualitystring_to_array("I" * len(r2_seq))
        s2.set_tag("MM", mm2)
        s2.set_tag("ML", ml2)
        out_bam.write(s2)

        # 3) Forward explicit '?' mode read on 135..160 covering AAAAA at 0-based 140..144 (1-based 141..145):
        #    - pos 1-based 141: explicit ML=245 -> mC=1
        #    - pos 1-based 142: explicit ML=128 (~0.50 ambiguous) -> skipped from BOTH mC and uC
        #    - pos 1-based 143: explicit ML=10 (~0.04 canonical) -> uC=1
        #    - pos 1-based 144: unlisted in '?' mode -> NOT counted as uC
        r3_seq = chr1_seq[135:160]
        mm3, ml3 = _build_mm_tag(
            r3_seq,
            reverse=False,
            calls=[
                ("A", "a", 0, [(5, 245), (6, 128), (7, 10)]),
            ],
        )
        s3 = pysam.AlignedSegment(header)
        s3.query_name = "TST_READ_EXP_3"
        s3.flag = 0
        s3.reference_id = 0
        s3.reference_start = 135
        s3.mapping_quality = 50
        s3.cigarstring = f"{len(r3_seq)}M"
        s3.query_sequence = r3_seq
        s3.query_qualities = pysam.qualitystring_to_array("I" * len(r3_seq))
        s3.set_tag("MM", mm3)
        s3.set_tag("ML", ml3)
        out_bam.write(s3)

        # 4) Low-MAPQ read on CHR1 (should be dropped cleanly by -q 20)
        s4 = pysam.AlignedSegment(header)
        s4.query_name = "TST_READ_LOWMAPQ"
        s4.flag = 0
        s4.reference_id = 0
        s4.reference_start = 10
        s4.mapping_quality = 5
        s4.cigarstring = f"{len(r1_seq)}M"
        s4.query_sequence = r1_seq
        s4.query_qualities = pysam.qualitystring_to_array("I" * len(r1_seq))
        s4.set_tag("MM", mm1)
        s4.set_tag("ML", ml1)
        out_bam.write(s4)

        # 5) Forward read on plasmid TST_BACT_PLAS1 covering GATC (0-based 31 -> 1-based 32)
        p_seq = plas1_seq[20:50]
        mm_p, ml_p = _build_mm_tag(
            p_seq,
            reverse=False,
            calls=[("A", "a", 1, [(31 - 20, 240)])],
        )
        sp = pysam.AlignedSegment(header)
        sp.query_name = "TST_READ_PLAS_1"
        sp.flag = 0
        sp.reference_id = 1
        sp.reference_start = 20
        sp.mapping_quality = 60
        sp.cigarstring = f"{len(p_seq)}M"
        sp.query_sequence = p_seq
        sp.query_qualities = pysam.qualitystring_to_array("I" * len(p_seq))
        sp.set_tag("MM", mm_p)
        sp.set_tag("ML", ml_p)
        out_bam.write(sp)

    sorted_bam = work / "bact.bam"
    pysam.sort("-o", str(sorted_bam), str(unsorted_bam))
    pysam.index(str(sorted_bam))
    return {"chr1_len": len(chr1_seq), "plas1_len": len(plas1_seq)}


def _read_h5_rows(path: Path) -> tuple[dict[int, tuple[int, int, int]], dict[str, object]]:
    rows: dict[int, tuple[int, int, int]] = {}
    attrs: dict[str, object] = {}
    with h5py.File(path, "r") as fh:
        for k, v in fh.attrs.items():
            attrs[k] = v.decode("utf-8") if isinstance(v, bytes) else v.item() if hasattr(v, "item") else v
        data = fh["methylation_data"][:]
        for rec in data:
            strand = (int(rec["tnc"]) >> 7) & 1
            rows[int(rec["pos"])] = (int(rec["mC"]), int(rec["uC"]), strand)
    return rows, attrs


def test_mod_bam_end_to_end(tmp_path: Path) -> None:
    bin_path = _resolve_extractor_bin()
    work = tmp_path / "TST-0000-0001_work"
    work.mkdir()
    _write_synthetic_bacterial_fixture(work)

    out_dir = work / "TST-0000-0001"
    out_dir.mkdir()
    cmd = [
        str(bin_path),
        "--mod-bam",
        "--mod-contexts",
        "m6A,m4C,5mC",
        "-t",
        "2",
        "-q",
        "20",
        "-p",
        "0",
        "-c",
        "1",
        "-f",
        "both",
        "-m",
        str(work / "chrom_mapping.json"),
        "-o",
        str(out_dir),
        str(work / "bact.bam"),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"stderr:\n{proc.stderr}"

    # Verify HDF5 outputs + attributes + exact strand-specific calls
    m6a_rows, m6a_attrs = _read_h5_rows(out_dir / "TST_BACT_CHR1-m6A.h5")
    assert m6a_attrs["context"] == "m6A"
    assert m6a_attrs["mod_code"] == "a"
    assert m6a_attrs["strand_specific"] == 1
    assert m6a_attrs["coord_base"] == 1
    assert m6a_attrs["caller"] == "goliath_extractor_modbam"

    # GATC on CHR1: pos 22 ('+') methylated, pos 23 ('-') methylated from reverse read
    assert m6a_rows[22] == (1, 0, 0)
    assert m6a_rows[23] == (1, 0, 1)
    # Asymmetric GCACGT (1-based 101..106): pos 103 ('A','+') methylated, pos 106 ('T','-') unmodified via implicit '.' mode
    assert m6a_rows[103] == (1, 0, 0)
    assert m6a_rows[106] == (0, 1, 1)
    # Explicit '?' mode: pos 141 mC=1, pos 142 ambiguous skipped, pos 143 uC=1, pos 144 unlisted skipped
    assert m6a_rows[141] == (1, 0, 0)
    assert 142 not in m6a_rows
    assert m6a_rows[143] == (0, 1, 0)
    assert 144 not in m6a_rows

    # Plasmid GATC pos 32 ('+') methylated
    plas_m6a, _ = _read_h5_rows(out_dir / "TST_BACT_PLAS1-m6A.h5")
    assert plas_m6a[32] == (1, 0, 0)

    # Multi-mod CCAGG on CHR1: pos 62 ('+') is m4C=1 (and NOT counted as 5mC uC!)
    m4c_rows, m4c_attrs = _read_h5_rows(out_dir / "TST_BACT_CHR1-m4C.h5")
    m5c_rows, m5c_attrs = _read_h5_rows(out_dir / "TST_BACT_CHR1-5mC.h5")
    assert m4c_attrs["mod_code"] == "21839"
    assert m5c_attrs["mod_code"] == "m"
    assert m4c_rows[62] == (1, 0, 0)
    assert m5c_rows.get(62) is None
    # Reverse read G at pos 65 ('-') is 5mC methylated
    assert m5c_rows[65] == (1, 0, 1)

    # Text output prints context name instead of "???"
    txt_lines = (out_dir / "TST_BACT_CHR1-m6A.txt").read_text(encoding="utf-8").splitlines()
    assert any("\tm6A\t" in line for line in txt_lines)
    assert not any("???" in line for line in txt_lines)

    # Extraction manifest & context sidecar metadata
    manifest = json.loads((out_dir / "TST-0000-0001.extraction_manifest.json").read_text(encoding="utf-8"))
    meta = manifest["metadata"]
    assert meta["extraction_mode"] == "mod_bam"
    assert meta["contexts_extracted"] == ["m6A", "m4C", "5mC"]
    summary = manifest["summary"]
    assert summary["chromosomes_processed"] == 2
    assert set(summary["by_context"].keys()) == {"m6A", "m4C", "5mC"}
    assert manifest["read_filtering"]["reads_dropped_low_mapq"] == 1

    ctx_json = json.loads((out_dir / "TST_BACT_CHR1-m4C.json").read_text(encoding="utf-8"))
    assert ctx_json["metadata"]["extraction_mode"] == "mod_bam"
    assert ctx_json["metadata"]["mod_code"] == "21839"
    assert ctx_json["metadata"]["strand_specific"] is True


def test_mod_bam_cli_validation(tmp_path: Path) -> None:
    bin_path = _resolve_extractor_bin()
    bam = tmp_path / "dummy.bam"
    bam.write_bytes(b"")

    bad_combo = subprocess.run(
        [str(bin_path), "--mod-bam", "--mhap", "-o", str(tmp_path), str(bam)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_combo.returncode != 0

    bad_ctx = subprocess.run(
        [str(bin_path), "--mod-bam", "--mod-contexts", "bogus", "-o", str(tmp_path), str(bam)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_ctx.returncode != 0
