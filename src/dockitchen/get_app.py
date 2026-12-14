"""Where the dockitchen package and its Claude Code plugin come from, for the pages that say how to install them (the
Library's "Get the DocKitchen app" section, 0.2.2). The same commands as the app's Instructions page and
docs/how-to/use-it-from-ai-tools.md. Kept out of the page files, which name no organization."""
REPO = "https://github.com/DataKitchen/dockitchen"
MARKETPLACE = "DataKitchen/dockitchen"      # `claude plugin marketplace add <this>`


def install_line(version: str) -> str:
    """The command that installs the `dockitchen` command at `version`, or brings it to that version."""
    return f"uv tool install --force git+{REPO}@v{version}"
