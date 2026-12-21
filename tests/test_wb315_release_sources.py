"""El ZIP, la fuente compilada y su recibo deben compartir bytes inmutables."""

import hashlib
import subprocess
import zipfile

import pytest


@pytest.fixture
def committed(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.PIPE)

    git("init", "-q", "--initial-branch=codex/fixture")
    git("config", "core.autocrlf", "true")
    (repo / ".gitattributes").write_bytes(b"*.py text eol=lf\n")
    (repo / "entry.py").write_bytes(b"value = 315\r\n")
    (repo / "README.md").write_bytes(b"fuente sintetica\r\n")
    (repo / "nested").mkdir()
    (repo / "nested/inside.txt").write_bytes(b"otro archivo\n")
    git("add", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")
    return repo, git("rev-parse", "HEAD").decode().strip()


def test_sello_usa_blobs_git_y_no_worktree_crlf_o_modificado(committed, tmp_path):
    from scripts.wb315_release_sources import extract_sources, seal_sources, verify_source_tree

    repo, revision = committed
    (repo / "entry.py").write_bytes(b"value = 'cambio posterior no permitido'\r\n")
    archive = tmp_path / "source.zip"
    seal = seal_sources(repo, revision, archive)
    with zipfile.ZipFile(archive) as z:
        assert z.read("SkyClaw-MIT/entry.py") == b"value = 315\n"
        assert z.read("SkyClaw-MIT/README.md") == b"fuente sintetica\n"
    assert seal["revision"] == revision
    assert seal["files"]["entry.py"] == hashlib.sha256(b"value = 315\n").hexdigest()
    source = tmp_path / "build-source"
    extract_sources(archive, source, seal)
    verify_source_tree(source, seal)
    assert (source / "entry.py").read_bytes() == b"value = 315\n"


@pytest.mark.parametrize("drift", ["changed", "missing", "extra", "empty-extra"])
def test_verificacion_no_acepta_fuentes_modificadas_tras_sello(committed, tmp_path, drift):
    from scripts.wb315_release_sources import extract_sources, seal_sources, verify_source_tree

    repo, revision = committed
    archive, source = tmp_path / "source.zip", tmp_path / "build-source"
    seal = seal_sources(repo, revision, archive)
    extract_sources(archive, source, seal)
    if drift == "changed":
        (source / "entry.py").write_bytes(b"cambio")
    elif drift == "missing":
        (source / "entry.py").unlink()
    elif drift == "extra":
        (source / "extra.txt").write_bytes(b"extra")
    else:
        (source / "ExtraEmpty").mkdir()
    with pytest.raises(ValueError, match="fuente"):
        verify_source_tree(source, seal)


def test_zip_distinto_no_crea_arbol_de_build(committed, tmp_path):
    from scripts.wb315_release_sources import extract_sources, seal_sources

    repo, revision = committed
    archive, source = tmp_path / "source.zip", tmp_path / "build-source"
    seal = seal_sources(repo, revision, archive)
    with archive.open("ab") as stream:
        stream.write(b"modificacion posterior")
    with pytest.raises(ValueError, match="ZIP"):
        extract_sources(archive, source, seal)
    assert not source.exists()


def test_archivo_fuente_es_reproducible_y_no_reemplaza_entregas(committed, tmp_path):
    from scripts.wb315_release_sources import seal_sources

    repo, revision = committed
    first, second = tmp_path / "first.zip", tmp_path / "second.zip"
    assert seal_sources(repo, revision, first) == seal_sources(repo, revision, second)
    assert first.read_bytes() == second.read_bytes()
    with pytest.raises(FileExistsError):
        seal_sources(repo, revision, first)


def test_sello_desde_subdirectorio_conserva_el_arbol_completo(committed, tmp_path):
    from scripts.wb315_release_sources import seal_sources

    repo, revision = committed
    seal = seal_sources(repo / "nested", revision, tmp_path / "source.zip")
    assert set(seal["files"]) == {".gitattributes", "entry.py", "README.md", "nested/inside.txt"}


def test_replacement_refs_no_cambian_los_bytes_del_commit_sellado(committed, tmp_path):
    from scripts.wb315_release_sources import seal_sources

    repo, revision = committed
    original = subprocess.check_output(["git", "-C", str(repo), "rev-parse", revision + ":entry.py"]).decode().strip()
    replacement = (
        subprocess.check_output(["git", "-C", str(repo), "hash-object", "-w", "--stdin"], input=b"value = 999\n")
        .decode()
        .strip()
    )
    subprocess.run(["git", "-C", str(repo), "replace", original, replacement], check=True)
    archive = tmp_path / "source.zip"
    seal_sources(repo, revision, archive)
    with zipfile.ZipFile(archive) as z:
        assert z.read("SkyClaw-MIT/entry.py") == b"value = 315\n"
