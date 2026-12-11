engine: sapling
threshold: 0.75
high: 0.9
max_points: 8
min_chars: 300

# Reviewer: Sapling AI-text check

No model call. Sends the draft's paragraphs (plain text, no titles, headings, images or code) to Sapling's AI
detector (sapling.ai) with zero retention, and lists the sentences that read most like AI writing, highest first.

- `threshold`: a sentence scoring this or more becomes a point (0 to 1; 1 reads as AI).
- `high`: from this score a point is marked high; below it, medium.
- `max_points`: at most this many points per round.
- `min_chars`: text shorter than this is not sent.

Sapling's sentence scores are noisy, so the meta-reviewer weighs these points against the others: a plain,
specific sentence can score high. The overall score is shown on the canvas so drafts can be compared.
Key: SAPLING_API_KEY.
