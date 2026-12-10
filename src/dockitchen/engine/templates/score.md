Score the document below against the rubric.

<rubric>
{{RUBRIC}}</rubric>

<document>
{{DOCUMENT}}</document>

Score every criterion in the rubric, using the exact heading as the name. Each score is an integer from 1 to 5.

Write exactly one line per criterion, in this form: the name, a colon, the score, a pipe, then the reason in plain words. The reason quotes or names the text. Do not put quotation marks around the reason.

Return the lines between <text> and </text>, like this:

<text>
Thesis: 3 | The claim shows up in paragraph three.
Evidence: 4 | Each number in the second section has a source.
</text>

Include no other text inside the tags. Put nothing outside them.
