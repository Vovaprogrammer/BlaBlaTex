import { http, HttpResponse } from 'msw/http';
import { authHandlers } from './auth-handlers';
import { projectHandlers } from './project-handlers';
import { fileHandlers } from './file-handlers';
import { buildHandlers } from './build-handlers';
import { checkHandlers } from './check-handlers';
import { eventHandlers } from './event-handlers';
import { materialHandlers } from './material-handlers';
import { chatHandlers } from './chat-handlers';
import { planHandlers } from './plan-handlers';
import { changesetHandlers } from './changeset-handlers';
import { settingsHandlers } from './settings-handlers';
import { failure } from './responses';
import { ownedProject } from './data';

export const handlers = [
  ...authHandlers,
  ...projectHandlers,
  ...fileHandlers,
  ...buildHandlers,
  ...checkHandlers,
  ...eventHandlers,
  ...materialHandlers,
  ...chatHandlers,
  ...planHandlers,
  ...changesetHandlers,
  ...settingsHandlers,
  http.get('/api/v1/projects/:pid/vkr/proposals', ({ params }) =>
    ownedProject(String(params.pid))?.project.kind === 'vkr'
      ? HttpResponse.json({ items: [], has_more: false })
      : failure(404, 'not_found', 'Проект ВКР не найден'),
  ),
  http.all('/api/v1/*', () => failure(404, 'not_found', 'Адрес API не найден')),
];
