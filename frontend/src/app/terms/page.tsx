export default function TermsPage() {
  return (
    <main className="mx-auto min-h-screen max-w-3xl px-5 py-12 text-slate-900">
      <h1 className="text-3xl font-bold">PR-Agent Terms of Use</h1>
      <p className="mt-2 text-sm text-slate-500">Effective 9 December 2026</p>

      <div className="mt-8 space-y-6 leading-7">
        <section>
          <h2 className="text-xl font-semibold">The service</h2>
          <p className="mt-2">
            PR-Agent is a free personal tracking assistant for Telegram. It is
            provided as is, without warranties, and may change, pause, or stop.
            Free-tier hosting means replies can occasionally be slow, and
            reminders are delivered on a best-effort basis: do not rely on it
            for anything time-critical or safety-critical.
          </p>
        </section>

        <section>
          <h2 className="text-xl font-semibold">Estimates are not advice</h2>
          <p className="mt-2">
            Calorie and protein figures are approximations. Spending totals,
            budget alerts and summaries reflect only what you recorded. Nothing
            PR-Agent shows is medical, nutritional, financial, or legal advice.
          </p>
        </section>

        <section>
          <h2 className="text-xl font-semibold">Fair use</h2>
          <p className="mt-2">
            Natural-language requests share a daily allowance per account so
            the free service stays available to everyone; slash commands keep
            working after it is used up. Do not use PR-Agent to break the law,
            to store other people&apos;s personal data without their permission,
            or to attack, overload, or reverse-engineer the service. Accounts
            that do may be blocked.
          </p>
        </section>

        <section>
          <h2 className="text-xl font-semibold">Your content</h2>
          <p className="mt-2">
            You own what you record. You let PR-Agent store and process it only
            to provide the service to you, as described in the{' '}
            <a href="/privacy" className="underline">
              Privacy notice
            </a>
            . You can export or permanently delete it at any time with /export
            and /deleteaccount.
          </p>
        </section>

        <section>
          <h2 className="text-xl font-semibold">Liability</h2>
          <p className="mt-2">
            To the extent the law allows, the operator is not liable for missed
            reminders, lost data, incorrect estimates, or any indirect loss
            arising from use of the free service. Keep your own copy of
            anything important.
          </p>
        </section>

        <section>
          <h2 className="text-xl font-semibold">Contact</h2>
          <p className="mt-2">
            Send /feedback in the chat, or contact the operator through the
            public repository.
          </p>
        </section>
      </div>
    </main>
  );
}
