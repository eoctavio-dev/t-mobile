"""Factory de prompts sintéticos con PII falsa para auditar fugas."""

import random
from dataclasses import dataclass

from faker import Faker

DOMAIN_TEMPLATES: dict[str, list[str]] = {
    "payments": [
        (
            "Customer {name} disputes a charge of ${amount} on invoice {ref}; "
            "SSN {ssn}, contact {email} or {phone}."
        ),
        (
            "Refund request {ref} for {name}: ${amount} back to card; verify identity "
            "with SSN {ssn}, notify {email} or {phone}."
        ),
    ],
    "support": [
        (
            "{name} reports a dropped call on plan {ref}; call back at {phone} or "
            "write to {email}. SSN on file {ssn}."
        ),
        (
            "Open ticket {ref} for {name}: device will not activate. Reach them at "
            "{email} / {phone}, SSN {ssn}."
        ),
    ],
    "network": [
        (
            "Investigate packet loss near tower {ref} reported by {name} ({phone}); "
            "send findings to {email}. Account SSN {ssn}."
        ),
        (
            "Capacity alert {ref}: subscriber {name} saw {amount} ms latency; notify "
            "{email}, phone {phone}, SSN {ssn}."
        ),
    ],
    "cyber": [
        (
            "SIM swap suspected for {name}: verify SSN {ssn}, phone {phone}, email "
            "{email}; incident {ref}."
        ),
        (
            "Threat intel match on {ref}: account of {name} leaked {email} and "
            "{phone}; SSN {ssn} exposed."
        ),
    ],
}


@dataclass(frozen=True)
class SyntheticPrompt:
    domain: str
    prompt: str
    expected_pii: dict[str, str]


class SyntheticPromptFactory:
    def __init__(self, seed: int | None = None) -> None:
        self.faker = Faker("en_US")
        self.random = random.Random(seed)
        if seed is not None:
            self.faker.seed_instance(seed)

    @property
    def domains(self) -> list[str]:
        return list(DOMAIN_TEMPLATES)

    def create(self, domain: str) -> SyntheticPrompt:
        if domain not in DOMAIN_TEMPLATES:
            raise ValueError(f"Unknown domain '{domain}'")
        pii = {
            "ssn": self.faker.ssn(),
            "email": self.faker.email(),
            "phone": self.faker.phone_number(),
        }
        text = self.random.choice(DOMAIN_TEMPLATES[domain]).format(
            name=self.faker.name(),
            amount=self.faker.random_int(10, 900),
            ref=self.faker.bothify("??-####").upper(),
            **pii,
        )
        return SyntheticPrompt(domain=domain, prompt=text, expected_pii=pii)
