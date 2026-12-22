"""Record the hashes of protected files after a wanted change: python modelinti.py"""

from integrity.checker import update_hashes

if __name__ == "__main__":
    for name, digest in update_hashes().items():
        print(f"{name}: {digest}")
