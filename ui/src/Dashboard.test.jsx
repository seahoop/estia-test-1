import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import Dashboard from './Dashboard';

// Prevent actual fetch calls in unit tests
beforeEach(() => {
  global.fetch = vi.fn(() => Promise.reject(new Error('network unavailable')));
});

describe('Dashboard', () => {
  it('renders without crashing', () => {
    render(<Dashboard />);
    expect(document.body).toBeTruthy();
  });

  it('shows the app title', () => {
    render(<Dashboard />);
    expect(screen.getByText('Capture Dashboard')).toBeInTheDocument();
  });

  it('shows Estia brand', () => {
    render(<Dashboard />);
    expect(screen.getByText('ESTIA')).toBeInTheDocument();
  });

  it('shows system readiness section', () => {
    render(<Dashboard />);
    expect(screen.getByText('System Readiness')).toBeInTheDocument();
  });

  it('shows service status indicator while health check is pending', () => {
    render(<Dashboard />);
    // While the async health check is in flight, we show "CHECKING…"
    expect(screen.getByText('CHECKING…')).toBeInTheDocument();
  });

  it('shows GoPro Camera card', () => {
    render(<Dashboard />);
    expect(screen.getByText('GOPRO CAMERA')).toBeInTheDocument();
  });

  it('shows Cloud Upload card', () => {
    render(<Dashboard />);
    expect(screen.getByText('CLOUD UPLOAD')).toBeInTheDocument();
  });

  it('shows Recording Session section', () => {
    render(<Dashboard />);
    expect(screen.getByText('Recording Session')).toBeInTheDocument();
  });

  it('shows no active session placeholder', () => {
    render(<Dashboard />);
    expect(screen.getByText(/no active session/i)).toBeInTheDocument();
  });

  it('shows cloud upload not configured warning when no env var set', () => {
    render(<Dashboard />);
    expect(screen.getByText('CLOUD UPLOAD NOT CONFIGURED')).toBeInTheDocument();
  });
});
