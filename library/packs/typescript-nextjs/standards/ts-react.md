---
description: React components, state and accessibility
---

# React

## Components

- Function components with typed props; one component per file for anything reused.
- Use the design system's components and tokens; never hard-code a colour, spacing or font. Theming is token
  overrides only.
- Derive values during render instead of copying props into state. `useEffect` is for synchronising with
  something outside React, not for computing data.
- Keys are stable ids, never array indexes for lists that change.
- Memoise (`useMemo`, `useCallback`, `memo`) only for a measured problem.

## State

- Server state in the data library, form state in the form library (or local state), URL state in the URL
  (filters, tabs, selected item), and global client state only when it really is global.
- An action with side effects beyond the obvious asks for confirmation; something that cannot be undone says
  so.

## Accessibility

- Semantic elements first (`button`, `a`, `label`, headings in order); ARIA only where HTML has no element.
- Every input has a label, every image an `alt` (empty when decorative), and every interactive element works
  with the keyboard with a visible focus.
- Layouts work at phone width; colour is never the only signal.

## Tests

- Testing Library through what the user sees: roles, labels and text, not class names or internals.
- Test behaviour (a click shows the error, a submit calls the API with these values), not snapshots of markup.
