import json

from django.core.management.base import BaseCommand, CommandError

from apps.ledger.reconciliation import reconcile_ledger


class Command(BaseCommand):
    help = "Check the consistency of the ledger."

    def handle(self, *args, **options):
        result = reconcile_ledger()

        report = json.dumps(
            result,
            indent=2,
            default=str,
        )

        if result["ok"]:
            self.stdout.write(report)
            self.stdout.write(
                self.style.SUCCESS(
                    "Ledger reconciliation passed."
                )
            )
        else:
            self.stderr.write(report)

            raise CommandError(
                f"Ledger reconciliation failed: "
                f"{result['issue_count']} issue(s) found."
            )