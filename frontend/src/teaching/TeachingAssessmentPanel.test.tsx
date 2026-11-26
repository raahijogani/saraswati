import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import {
  TeachingAssessmentPanel,
  type AssessmentPrompt,
  type TeachingAssessmentPanelProps,
} from './TeachingAssessmentPanel';

const PLAN_ID = '11111111-2222-4333-8444-555555555555';
const OTHER_PLAN_ID = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee';

const lesson = {
  title: 'Backend-reported lesson',
  content: 'A supported claim.[^source-1]',
  citations: [{
    id: 'source-1',
    label: '[source-1]',
    title: 'Supplied reference',
    url: 'https://example.test/reference',
  }],
};

const multipleChoice: AssessmentPrompt = {
  id: 'prompt-1',
  format: 'multiple-choice',
  question: 'Which explanation did the source provide?',
  options: [
    { id: 'option-a', label: 'The first supplied option' },
    { id: 'option-b', label: 'The second supplied option' },
  ],
};

const baseProps: TeachingAssessmentPanelProps = {
  planId: PLAN_ID,
  lessonState: { planId: PLAN_ID, status: 'completed', data: lesson },
  assessmentState: { planId: PLAN_ID, status: 'completed', data: multipleChoice },
};

describe('TeachingAssessmentPanel', () => {
  it('renders only supplied teaching content and supplied citations', () => {
    render(<TeachingAssessmentPanel {...baseProps} />);

    expect(screen.getByRole('article', { name: 'Backend-reported lesson' })).toHaveTextContent(
      'A supported claim.',
    );
    expect(screen.getByText('Supplied reference')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /source-1/i })).toHaveAttribute(
      'href',
      '#citation-source-1',
    );
  });

  it.each([
    ['pending', 'Teaching is pending.', 'Assessment is pending.'],
    ['failed', 'Teaching request failed.', 'Assessment request failed.'],
    ['unavailable', 'Grounded teaching content is unavailable.', 'Assessment questions are unavailable.'],
  ] as const)('reports %s status without adding lesson or question data', (status, lessonMessage, assessmentMessage) => {
    const emptyProps: TeachingAssessmentPanelProps = {
      planId: PLAN_ID,
      lessonState: { planId: PLAN_ID, status },
      assessmentState: { planId: PLAN_ID, status },
    };

    render(<TeachingAssessmentPanel {...emptyProps} />);

    expect(screen.getByText(lessonMessage)).toBeInTheDocument();
    expect(screen.getByText(assessmentMessage)).toBeInTheDocument();
    expect(screen.queryByRole('article')).not.toBeInTheDocument();
    expect(screen.queryByRole('radio')).not.toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
  });

  it('supports multiple-choice drafts and requires a separate reasoning elaboration', () => {
    render(<TeachingAssessmentPanel {...baseProps} />);

    fireEvent.click(screen.getByRole('radio', { name: 'The second supplied option' }));
    fireEvent.change(screen.getByRole('textbox', { name: 'Explain your reasoning' }), {
      target: { value: 'I used the explanation in the provided lesson.' },
    });

    expect(screen.getByRole('radio', { name: 'The second supplied option' })).toBeChecked();
    expect(screen.getByRole('textbox', { name: 'Explain your reasoning' })).toHaveValue(
      'I used the explanation in the provided lesson.',
    );
    expect(screen.getByText('Draft only. No answer evaluation or progress update is available.')).toBeInTheDocument();
  });

  it('supports free-response and reasoning as distinct learner fields', () => {
    const prompt: AssessmentPrompt = {
      id: 'prompt-free',
      format: 'free-response',
      question: 'Describe the relationship using your own words.',
    };
    render(
      <TeachingAssessmentPanel
        {...baseProps}
        assessmentState={{ planId: PLAN_ID, status: 'completed', data: prompt }}
      />,
    );

    fireEvent.change(screen.getByRole('textbox', { name: /Describe the relationship.*Your answer/ }), {
      target: { value: 'My response.' },
    });
    fireEvent.change(screen.getByRole('textbox', { name: 'Explain your reasoning' }), {
      target: { value: 'This is why I think so.' },
    });

    expect(screen.getByRole('textbox', { name: /Describe the relationship.*Your answer/ })).toHaveValue(
      'My response.',
    );
    expect(screen.getByRole('textbox', { name: 'Explain your reasoning' })).toHaveValue(
      'This is why I think so.',
    );
  });

  it('preserves assessment draft and focused field when a pending update retains the prompt', () => {
    const { rerender } = render(<TeachingAssessmentPanel {...baseProps} />);
    const answer = screen.getByRole('radio', { name: 'The first supplied option' });
    const reasoning = screen.getByRole('textbox', { name: 'Explain your reasoning' });
    fireEvent.click(answer);
    fireEvent.change(reasoning, { target: { value: 'Keep this reasoning.' } });
    reasoning.focus();

    rerender(
      <TeachingAssessmentPanel
        {...baseProps}
        assessmentState={{ planId: PLAN_ID, status: 'pending' }}
      />,
    );

    expect(screen.getByRole('radio', { name: 'The first supplied option' })).toBeChecked();
    expect(screen.getByRole('textbox', { name: 'Explain your reasoning' })).toBe(reasoning);
    expect(reasoning).toHaveValue('Keep this reasoning.');
    expect(reasoning).toHaveFocus();
    expect(screen.getByText('Assessment is pending.')).toBeInTheDocument();
  });

  it('masks stale plan data and does not invent lesson content, answers, or assessment results', () => {
    const { rerender } = render(
      <TeachingAssessmentPanel
        {...baseProps}
        lessonState={{ planId: OTHER_PLAN_ID, status: 'completed', data: lesson }}
        assessmentState={{ planId: OTHER_PLAN_ID, status: 'completed', data: multipleChoice }}
      />,
    );

    expect(screen.getByText('Teaching is pending.')).toBeInTheDocument();
    expect(screen.getByText('Assessment is pending.')).toBeInTheDocument();
    expect(screen.queryByRole('article')).not.toBeInTheDocument();
    expect(screen.queryByRole('radio')).not.toBeInTheDocument();

    rerender(
      <TeachingAssessmentPanel
        planId={PLAN_ID}
        lessonState={{ planId: PLAN_ID, status: 'completed', data: null }}
        assessmentState={{ planId: PLAN_ID, status: 'completed', data: null }}
      />,
    );

    expect(screen.getByText('Teaching completed, but no lesson content was returned.')).toBeInTheDocument();
    expect(screen.getByText('Assessment completed, but no question was returned.')).toBeInTheDocument();
    expect(screen.queryByText(/correct|mastery|progress|citation/i)).not.toBeInTheDocument();
  });
});
