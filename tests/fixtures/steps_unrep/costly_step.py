"""A non-reproducible test step: one model call, and one line appended to the marker file it is given."""
from dockitchen import step_api


def run(doc: str, ctx: step_api.StepContext) -> str:
    answer = ctx.model("You answer.", "Once.", role="writer")
    with open(ctx.params["marker"], "a") as f:
        f.write("ran\n")
    return doc.rstrip("\n") + f"\n\n{answer}\n"


if __name__ == "__main__":
    step_api.run(run)
