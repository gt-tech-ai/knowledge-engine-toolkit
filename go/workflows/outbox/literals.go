package outbox

const (
	// noLag is the named value used where no lag applies.
	noLag = 0.0

	// backoffHalfDivisor is the named value used where backoff half divisor applies.
	backoffHalfDivisor = 2

	// textLane is the literal "lane".
	textLane = "lane"

	// backoffFactor multiplies the delay after each failed pass.
	backoffFactor = 2

	// textOutboxID is the log key for a row's id.
	textOutboxID = "outbox_id"

	// textAttempt is the log key for the attempt in progress.
	textAttempt = "attempt"

	// textMaxAttempts is the log key for the lane's attempt cap.
	textMaxAttempts = "max_attempts"

	// textErrorCode is the log key for the send error's code.
	textErrorCode = "error_code"

	// textNextAttemptAt is the log key for a retried row's next attempt time.
	textNextAttemptAt = "next_attempt_at"

	// textReason is the log key for a parked row's reason.
	textReason = "reason"

	// reasonExhausted is the park reason for a row on its last attempt.
	reasonExhausted = "attempts_exhausted"

	// reasonPermanent is the park reason for a permanent send error under
	// ParkOnPermanent.
	reasonPermanent = "permanent_error"

	// msgRetried is the warn line for a committed retry.
	msgRetried = "outbox relay: delivery failed, retry scheduled"

	// msgParked is the error line for a committed park.
	msgParked = "outbox relay: delivery failed, row parked"
)
