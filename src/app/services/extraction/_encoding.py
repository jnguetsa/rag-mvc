def decode_text(content: bytes) -> str:
    """Décode un fichier texte de façon tolérante (UTF-8, UTF-16, Windows-1252)."""
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = content.decode("utf-16", errors="replace")
    else:
        for encoding in ("utf-8-sig", "cp1252"):
            try:
                text = content.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = content.decode("latin-1", errors="replace")
    return text.replace("\x00", "")  # PostgreSQL refuse le caractère nul
