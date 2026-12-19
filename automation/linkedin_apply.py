"""Print the manual LinkedIn search URLs for the current résumé."""
from urllib.parse import urlencode
from backend import config


def searches():
    for role in config.target_roles():
        for location in config.target_locations() or [""]:
            yield "https://www.linkedin.com/jobs/search/?" + urlencode(
                {"keywords": role, "location": location, "sortBy": "DD"}
            )


if __name__ == "__main__":
    print(*searches(), sep="\n")
    print("Import a posting in the jobctl dashboard to rank it and prepare your CV.")
