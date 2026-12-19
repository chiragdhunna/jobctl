"""Print manual Indeed searches for the current résumé."""
from urllib.parse import urlencode
from backend import config


def searches():
    for role in config.target_roles():
        for location in config.target_locations() or [""]:
            domain = {"India": "in", "United Kingdom": "uk"}.get(location, "www")
            yield f"https://{domain}.indeed.com/jobs?" + urlencode(
                {"q": role, "l": location, "sort": "date"}
            )


if __name__ == "__main__":
    print(*searches(), sep="\n")
    print("Import a posting in the jobctl dashboard to rank it and prepare your CV.")
