"""Attach documents to a ticket and point a section of its body at them."""

import re
from collections.abc import Mapping, Sequence

from fugue.core.flow.actions.action import Action
from fugue.core.flow.sections import Sections
from fugue.models import Artifact


class PublishDocuments(Action):
    PARTS = ("Attach the documents", "Write the section")

    async def perform(
        self, number: int, section: str, text: str, documents: Mapping[str, str]
    ) -> Sequence[Artifact]:
        """Attach each document to the ticket under its name, and write `text` as the section of
        the ticket's body, with every mention of the name of a document on the ticket turned into a
        link to it.

        A document is created and never edited, so a name that is already on the ticket is an
        error of the caller's numbering."""
        stored: list[Artifact] = []
        async with self.part(self.PARTS[0]) as part:
            for name, body in documents.items():
                stored.append(await self.github.artifact.create(number, name, body))
            part.detail = ", ".join(documents)
        async with self.part(self.PARTS[1]):
            ticket = await self.github.issue.get(number)
            known = {item.name: item.url for item in await self.github.artifact.list(number)}
            linked = self.link(text, known | {item.name: item.url for item in stored})
            await self.github.issue.edit(number, body=Sections.put(ticket.body, section, linked))
        return stored

    @staticmethod
    def link(text: str, urls: Mapping[str, str]) -> str:
        """The text with each document name, in backticks or not, as a link to its address."""
        if not urls:
            return text
        names = "|".join(re.escape(name) for name in sorted(urls, key=len, reverse=True))
        return re.sub(
            rf"`?\b({names})\b`?",
            lambda match: f"[`{match.group(1)}`]({urls[match.group(1)]})",
            text,
        )
