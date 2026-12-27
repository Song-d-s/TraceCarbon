import '@testing-library/jest-dom/vitest';
import { vi } from 'vitest';

// jsdom does not implement scrolling; the shell calls scrollTo on navigation.
vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
