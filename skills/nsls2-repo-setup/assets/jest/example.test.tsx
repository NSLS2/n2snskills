// Reference only: replace it with a real test of the project's own component
// or hook. Types come from @jest/globals, so no @types/jest is needed.
import { describe, expect, test } from '@jest/globals';
import { render, screen } from '@testing-library/react';

function Greeting({ name }: { name: string }) {
  return <h1>Hello, {name}</h1>;
}

describe('Greeting', () => {
  test('shows the name', () => {
    render(<Greeting name="NSLS-II" />);
    expect(screen.getByRole('heading')).toHaveTextContent('Hello, NSLS-II');
  });
});
