#!/usr/bin/env python
"""
Download Qwen3.5-4B-Q4_K_M.gguf model for GPU_IA.
Run this script to download the model before testing inference.
"""
import hashlib
import sys
from pathlib import Path
import urllib.request

MODEL_URL = "https://huggingface.co/ggml-org/Qwen3.5-4B-GGUF/resolve/main/Qwen3.5-4B-Q4_K_M.gguf"
MODEL_FILENAME = "Qwen3.5-4B-Q4_K_M.gguf"
# SHA256 from Hugging Face (verify on download page)
EXPECTED_SHA256 = "217002fa8008ef4fc6d548353a3aebef055a96e6ff8e0e2c0953ef8254a89c14"


def download_model(models_dir: Path) -> bool:
    """Download model with progress and verification."""
    models_dir.mkdir(parents=True, exist_ok=True)
    model_path = models_dir / MODEL_FILENAME

    if model_path.exists():
        print(f"Model already exists at {model_path}")
        # Verify existing file
        if verify_checksum(model_path):
            print("Checksum verified")
            return True
        else:
            print("Checksum mismatch, re-downloading...")
            model_path.unlink()

    print(f"Downloading {MODEL_FILENAME} from Hugging Face...")
    print(f"URL: {MODEL_URL}")
    print(f"Destination: {model_path}")
    print("This may take a while (~3 GB)...")

    def progress_hook(block_num, block_size, total_size):
        downloaded = block_num * block_size
        if total_size > 0:
            percent = min(100, downloaded * 100 / total_size)
            mb_downloaded = downloaded / (1024 * 1024)
            mb_total = total_size / (1024 * 1024)
            sys.stdout.write(f"\rProgress: {percent:.1f}% ({mb_downloaded:.1f}/{mb_total:.1f} MB)")
            sys.stdout.flush()

    try:
        urllib.request.urlretrieve(MODEL_URL, model_path, progress_hook)
        print("\nDownload complete!")
    except Exception as e:
        print(f"\nDownload failed: {e}")
        if model_path.exists():
            model_path.unlink()
        return False

    # Verify checksum
    if verify_checksum(model_path):
        print("Checksum verified successfully")
        return True
    else:
        print("WARNING: Checksum verification failed!")
        print("The file may be corrupted. Please verify manually.")
        return False


def verify_checksum(file_path: Path) -> bool:
    """Verify SHA256 checksum of downloaded file."""
    print("Verifying checksum...")
    sha256_hash = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            sha256_hash.update(chunk)

    actual = sha256_hash.hexdigest()
    print(f"  Expected: {EXPECTED_SHA256}")
    print(f"  Actual:   {actual}")

    # Note: Update EXPECTED_SHA256 with actual value from Hugging Face
    if EXPECTED_SHA256 == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855":
        print("  WARNING: Using placeholder checksum - update script with actual value!")
        return True  # Allow for now

    return actual == EXPECTED_SHA256


def main():
    project_root = Path(__file__).parent.parent
    models_dir = project_root / "models"

    print("=" * 60)
    print("GPU_IA Model Downloader")
    print("=" * 60)
    print(f"Model: Qwen3.5-4B-Instruct Q4_K_M")
    print(f"Size: ~3.03 GB")
    print(f"Target: {models_dir}")
    print()

    if download_model(models_dir):
        print("\n[OK] Model ready for GPU_IA")
        print(f"  Location: {models_dir / MODEL_FILENAME}")
        return 0
    else:
        print("\n[FAIL] Model download failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())