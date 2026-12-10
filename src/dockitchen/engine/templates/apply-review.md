Apply review points to one part of a document. The author picked the points to act on. Act on those and ignore the rest of the review.

The document follows, with id markers above each element.

<document>
{{DOCUMENT}}</document>

Target id: {{TARGET}}

Current text of the target:

<target>
{{TARGET_TEXT}}</target>

The review, for context:

{{REVIEWS}}

The points the author picked, which are your instructions:

{{INSTRUCTION}}

Return the whole target with those points applied, and nothing outside the target. After </text>, list each point you applied and each you could not.

Copy the marker lines of the elements you keep into <text>, exactly as written. Leave new elements unmarked.

Put the new text between <text> and </text>. Put anything else after </text>: a change report, questions, or a request for a story you need from the author. Write nothing before <text>.

Never invent an anecdote, a customer, a number, or a quote. When the text needs one, leave a bracketed slot such as [story needed: a time a test caught bad data] and ask for it after </text>.
