# Interaction components

Copy this directory into a React project with TSX and CSS imports. Import the public components from the directory. The caller owns the state, translations and request identity.

```tsx
<HandoffCard title="Sign in" targetLabel="Orders" instruction="Use the business page."
  phase="waiting" verifyLabel="Check and continue" endLabel="End task"
  onVerify={checkPage} onEnd={stopTask} />
```

Use checking during verification, unavailable when the page needs attention, and ending while cancellation is pending. Supply a local reveal callback for switching pages. Theme overrides use the --wp-interaction-* variables in interaction.css.
