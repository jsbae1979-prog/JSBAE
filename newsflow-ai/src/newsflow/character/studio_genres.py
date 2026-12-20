"""Genre vocabulary shared by the character workspace and its director."""
from typing import Literal

Genre = Literal["comedy","heartwarming","daily","adventure","action","fantasy",
                "romance","mystery","horror","healing","twist","lesson"]

GENRE_DIRECTION = {
    "comedy": "Set up a believable expectation or mistake. Time the surprising result, reaction hold and playful sound accent to the action.",
    "heartwarming": "Establish what care costs the giver and why it matters to the receiver. Hold the moment of recognition with restrained music.",
    "daily": "Interrupt a recognizable routine with one small incident; let an ordinary choice change the outcome, with natural reactions and everyday sound.",
    "adventure": "Give the journey a destination and obstacle. Show how a choice makes travel possible, landmarks passing, and what arrival changes.",
    "action": "Give each movement an objective and a visible outcome. Establish geography, cut on impact and preserve the screen direction.",
    "fantasy": "Reveal a consistent extraordinary rule. Let a character discover its consequence through action, light and a distinctive sound motif.",
    "romance": "Let a gesture risk a change in the relationship. Give the other person a visible choice, a reaction hold and a reciprocal closing beat.",
    "mystery": "Pose a precise question, plant readable clues and let their connection earn the reveal. Use silence to draw attention to evidence.",
    "horror": "Give the character a reason to investigate or retreat. Build tension through negative space and offscreen sound, then reveal a consequence.",
    "healing": "Invite attention with a small discovery. Show how unhurried action changes the character’s feeling, with stable framing, natural sound and a calm close.",
    "twist": "Plant a visible detail whose meaning changes in the final beat; use a sound or framing callback.",
    "lesson": "Let a choice and its visible consequence carry the insight; finish on the character's response.",
}
