export default function PrivacyPage() {
  return (
    <main className="mx-auto min-h-screen max-w-3xl px-5 py-12 text-slate-900">
      <h1 className="text-3xl font-bold">PR-Agent Privacy Notice</h1>
      <p className="mt-2 text-sm text-slate-500">Effective 9 December 2026</p>

      <div className="mt-8 space-y-6 leading-7">
        <section>
          <h2 className="text-xl font-semibold">Who is responsible</h2>
          <p className="mt-2">
            PR-Agent is a free, independently run Telegram assistant. Its
            operator decides why and how your personal data is processed and
            is responsible for it (the &quot;data fiduciary&quot; under India&apos;s
            Digital Personal Data Protection Act, 2023).
          </p>
        </section>

        <section>
          <h2 className="text-xl font-semibold">What is stored</h2>
          <p className="mt-2">
            The records you deliberately create (work logs, notes, expenses,
            income, budgets, reminders, goals, meals and optional vault
            entries), your Telegram account identifier and public profile name,
            your preferences such as timezone, any feedback you send with
            /feedback, and limited operational metadata needed to run the
            service. When you first start the bot from a campaign link, the
            short campaign tag in that link (for example a video number) is
            stored so the operator can see which posts bring people in. Voice
            audio is downloaded for transcription and is not retained after
            processing.
          </p>
        </section>

        <section>
          <h2 className="text-xl font-semibold">How it is used</h2>
          <p className="mt-2">
            Data is used only to provide your private tracking, search,
            reminders, budget alerts, summaries, security controls and support,
            and to see aggregate usage counts (never the content of your
            records) so the service can be improved. It is not sold, and it is
            not used for advertising. Voice messages and natural-language
            requests are processed by the speech and language-model provider
            (Groq). The service runs on Render (Singapore region) and stores
            data in a Supabase PostgreSQL database. A typed, explicitly
            labelled vault save is parsed by application code before the intent
            model, and a vault value typed into the Mini App is sent directly to
            the PR-Agent API. A vault value spoken in a voice message is
            necessarily sent to the speech-to-text provider for transcription,
            but the resulting vault save is not sent to the intent model. If you
            ask for a stored item by label, the model receives the label, not
            the stored value; application code decrypts it only after your
            separate reveal confirmation.
          </p>
        </section>

        <section>
          <h2 className="text-xl font-semibold">Security and access</h2>
          <p className="mt-2">
            Access is tied to Telegram-signed identity and every record is
            scoped to its owner. Vault values use application-layer encryption
            and masked display. The general secret type accepts passwords and
            other private text without trying to decide whether the secret is
            suitable. The dedicated Aadhaar type intentionally accepts only the
            final four digits. No online service can promise zero risk: anyone
            choosing to store a password, recovery phrase, private key, OTP,
            PIN, CVV, card number, or other high-impact credential accepts the
            additional risk of placing it in an online service.
          </p>
        </section>

        <section>
          <h2 className="text-xl font-semibold">Your rights and controls</h2>
          <ul className="mt-2 list-disc space-y-1 pl-5">
            <li>
              <strong>Access:</strong> /export (or Export in the Mini App)
              downloads everything held about you. Vault values are
              intentionally excluded from ordinary exports.
            </li>
            <li>
              <strong>Correction:</strong> edit any record in the Mini App or by
              asking in the chat. Vault entries are create-only: delete one and
              create a new entry to replace it.
            </li>
            <li>
              <strong>Erasure and withdrawing consent:</strong> /deleteaccount
              permanently deletes your account and records. You can also stop
              using the bot at any time.
            </li>
            <li>
              <strong>Grievances:</strong> send /feedback in the chat, or
              contact the operator through the public repository. Requests are
              answered as soon as practical.
            </li>
          </ul>
        </section>

        <section>
          <h2 className="text-xl font-semibold">Children</h2>
          <p className="mt-2">
            PR-Agent is not intended for anyone under 18. Please do not use it
            without a parent or guardian&apos;s consent if you are under 18.
          </p>
        </section>

        <section>
          <h2 className="text-xl font-semibold">Retention</h2>
          <p className="mt-2">
            User records remain until you delete them. Processed Telegram chat
            messages are queued for best-effort deletion after 40 hours, while
            minimal operational metadata is pruned periodically. Telegram or a
            temporary delivery failure may delay or prevent chat deletion.
            Encrypted database backups, where kept, expire within 7 days.
          </p>
        </section>

        <p className="text-sm text-slate-500">
          See also the <a href="/terms.html" className="underline">Terms of use</a>.
        </p>
      </div>
    </main>
  );
}
