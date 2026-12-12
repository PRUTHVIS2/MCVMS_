import { fireEvent, render, screen } from '@testing-library/react';
import { RuleBuilder } from './RuleBuilder';

describe('RuleBuilder Component', () => {
  it('renders presets and updates live sentence summary on preset click', () => {
    const handleSpecChange = vi.fn();
    render(
      <RuleBuilder
        zoneName="Loading Bay"
        zoneShape="polygon"
        onSpecChange={handleSpecChange}
      />
    );

    // Initial default live sentence should be displayed
    const sentenceSummary = screen.getByTestId('live-sentence-summary');
    expect(sentenceSummary).toBeInTheDocument();
    expect(sentenceSummary.textContent).toContain('Raise a CRITICAL alert');

    // Select Heavy Vehicle Preset from dropdown
    const presetSelect = screen.getByTestId('select-preset');
    fireEvent.change(presetSelect, { target: { value: 'heavy_vehicle' } });

    expect(handleSpecChange).toHaveBeenCalled();
    expect(sentenceSummary.textContent).toContain(
      "Raise a CRITICAL alert if a truck or bus stays in 'Loading Bay' for 2 s, Mon-Sat 09:00-17:00"
    );
  });

  it('allows changing severity level dynamically', () => {
    const handleSpecChange = vi.fn();
    render(
      <RuleBuilder
        zoneName="Exit Lane"
        zoneShape="line"
        onSpecChange={handleSpecChange}
      />
    );

    // Click Medium severity
    const mediumBtn = screen.getByTestId('severity-btn-medium');
    fireEvent.click(mediumBtn);

    expect(handleSpecChange).toHaveBeenCalled();
    const sentenceSummary = screen.getByTestId('live-sentence-summary');
    expect(sentenceSummary.textContent).toContain('Raise a MEDIUM alert');
  });

  it('allows toggling schedule days and changing rule name', () => {
    const handleSpecChange = vi.fn();
    render(
      <RuleBuilder
        zoneName="North Gate"
        zoneShape="polygon"
        onSpecChange={handleSpecChange}
      />
    );

    // Edit rule name
    const nameInput = screen.getByTestId('input-rule-name');
    fireEvent.change(nameInput, { target: { value: 'Custom Night Rule' } });
    expect(handleSpecChange).toHaveBeenCalled();

    // Toggle day Sunday
    const sunBtn = screen.getByTestId('day-sun');
    fireEvent.click(sunBtn);
    expect(handleSpecChange).toHaveBeenCalled();
  });

  it('toggles Always armed option, hiding days/times and sending schedule: null', () => {
    const handleSpecChange = vi.fn();
    render(
      <RuleBuilder
        zoneName="Main Perimeter"
        zoneShape="polygon"
        onSpecChange={handleSpecChange}
      />
    );

    const alwaysArmedToggle = screen.getByTestId('toggle-always-armed');
    expect(alwaysArmedToggle).not.toBeChecked();

    // Days buttons and From/To time inputs should initially be visible
    expect(screen.getByTestId('day-mon')).toBeInTheDocument();
    expect(screen.getByTestId('input-from-time')).toBeInTheDocument();
    expect(screen.getByTestId('input-to-time')).toBeInTheDocument();

    // Check "Always armed"
    fireEvent.click(alwaysArmedToggle);
    expect(alwaysArmedToggle).toBeChecked();

    // Days and times inputs should now be hidden
    expect(screen.queryByTestId('day-mon')).not.toBeInTheDocument();
    expect(screen.queryByTestId('input-from-time')).not.toBeInTheDocument();
    expect(screen.queryByTestId('input-to-time')).not.toBeInTheDocument();

    // Last call to onSpecChange should have schedule: null
    const lastCallArg = handleSpecChange.mock.calls[handleSpecChange.mock.calls.length - 1][0];
    expect(lastCallArg.schedule).toBeNull();

    // Live sentence should display "... at all times"
    const sentenceSummary = screen.getByTestId('live-sentence-summary');
    expect(sentenceSummary.textContent).toContain('at all times');

    // Uncheck "Always armed" -> restores default schedule
    fireEvent.click(alwaysArmedToggle);
    expect(alwaysArmedToggle).not.toBeChecked();

    // Days and times inputs should be visible again
    expect(screen.getByTestId('day-mon')).toBeInTheDocument();
    expect(screen.getByTestId('input-from-time')).toBeInTheDocument();

    const restoredCallArg = handleSpecChange.mock.calls[handleSpecChange.mock.calls.length - 1][0];
    expect(restoredCallArg.schedule).not.toBeNull();
    expect(restoredCallArg.schedule.from).toBe('09:00');
    expect(restoredCallArg.schedule.to).toBe('17:00');
  });

  it('displays UI note about server wall clock and marks active dates as optional', () => {
    render(
      <RuleBuilder
        zoneName="Loading Bay"
        zoneShape="polygon"
        onSpecChange={vi.fn()}
      />
    );

    // Check UI help text mentions server's wall clock
    const clockHelp = screen.getByTestId('schedule-clock-help');
    expect(clockHelp.textContent).toMatch(/server's wall clock/i);

    // Active dates should be marked optional
    expect(screen.getByText(/Active from \(optional\)/i)).toBeInTheDocument();
    expect(screen.getByText(/Active until \(optional\)/i)).toBeInTheDocument();
  });

  it('does not include removed presets (person_no_id, unregistered_vehicle) in dropdown', () => {
    render(
      <RuleBuilder
        zoneName="Main Turnstile"
        zoneShape="polygon"
        onSpecChange={vi.fn()}
      />
    );

    expect(screen.queryByRole('option', { name: /Unregistered vehicle/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('option', { name: /Person without visible ID/i })).not.toBeInTheDocument();
  });

  it('renders person presets and updates spec when selecting person_in_zone', () => {
    const handleSpecChange = vi.fn();
    render(
      <RuleBuilder
        zoneName="Restricted Lab"
        zoneShape="polygon"
        onSpecChange={handleSpecChange}
      />
    );

    const presetSelect = screen.getByTestId('select-preset');
    expect(screen.getByRole('option', { name: /Person in zone/i })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: /Person stays too long/i })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: /Person count above threshold/i })).toBeInTheDocument();

    fireEvent.change(presetSelect, { target: { value: 'person_in_zone' } });
    expect(handleSpecChange).toHaveBeenCalled();

    const lastCall = handleSpecChange.mock.calls[handleSpecChange.mock.calls.length - 1][0];
    expect(lastCall.subject.kind).toBe('person');
    expect(lastCall.trigger.template).toBe('presence');
    expect(lastCall.trigger.min_seconds).toBe(10);

    const sentenceSummary = screen.getByTestId('live-sentence-summary');
    expect(sentenceSummary.textContent).toContain("person stays in 'Restricted Lab' for 10 s");
  });

  it('updates default clip size based on selected severity: low=0, medium=10+10, critical=15+20', () => {
    const handleSpecChange = vi.fn();
    render(
      <RuleBuilder
        zoneName="Exit Lane"
        zoneShape="line"
        onSpecChange={handleSpecChange}
      />
    );

    const preRollInput = screen.getByTestId('input-pre-roll') as HTMLInputElement;
    const holdInput = screen.getByTestId('input-hold') as HTMLInputElement;

    // 1. Click Low severity: default clip size should be 0s pre-roll and 0s hold
    const lowBtn = screen.getByTestId('severity-btn-low');
    fireEvent.click(lowBtn);

    let lastSpec = handleSpecChange.mock.calls[handleSpecChange.mock.calls.length - 1][0];
    expect(lastSpec.response.severity).toBe('low');
    expect(lastSpec.response.pre_roll_s).toBe(0);
    expect(lastSpec.response.hold_s).toBe(0);
    expect(preRollInput.value).toBe('0');
    expect(holdInput.value).toBe('0');

    // 2. Click Medium severity: default clip size should be 10s pre-roll and 10s hold
    const mediumBtn = screen.getByTestId('severity-btn-medium');
    fireEvent.click(mediumBtn);

    lastSpec = handleSpecChange.mock.calls[handleSpecChange.mock.calls.length - 1][0];
    expect(lastSpec.response.severity).toBe('medium');
    expect(lastSpec.response.pre_roll_s).toBe(10);
    expect(lastSpec.response.hold_s).toBe(10);
    expect(preRollInput.value).toBe('10');
    expect(holdInput.value).toBe('10');

    // 3. Click Critical severity: default clip size should be 15s pre-roll and 20s hold
    const criticalBtn = screen.getByTestId('severity-btn-critical');
    fireEvent.click(criticalBtn);

    lastSpec = handleSpecChange.mock.calls[handleSpecChange.mock.calls.length - 1][0];
    expect(lastSpec.response.severity).toBe('critical');
    expect(lastSpec.response.pre_roll_s).toBe(15);
    expect(lastSpec.response.hold_s).toBe(20);
    expect(preRollInput.value).toBe('15');
    expect(holdInput.value).toBe('20');
  });
});
