"""A sample step plugin: ask the model (through the engine) for one closing line and add it to the document."""
from dockitchen import step_api


def run(doc: str, ctx: step_api.StepContext) -> str:
    line = ctx.model("You write one short closing sentence for a note. Answer with the sentence only.",
                     doc, role="writer").strip().splitlines()[0]
    ctx.log(f"sample-step: the model said {line!r}")
    return doc.rstrip("\n") + f"\n\nClosing line: {line}\n"


if __name__ == "__main__":
    step_api.run(run)
