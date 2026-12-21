import { useId } from 'react';
import type { components } from '@/api/schema';
import { FormField } from '@/components/form-field';
import { Button } from '@/components/ui/button';

type VkrTitle = components['schemas']['VkrTitle'];
type VkrAssignment = components['schemas']['VkrAssignment'];

const titleFields = [
  ['direction', 'Направление подготовки'],
  ['profile', 'Профиль'],
  ['department', 'Кафедра'],
  ['supervisor', 'ФИО руководителя'],
] as const;
const otherTitleFields = [
  ['work_form', 'Форма работы'],
  ['reviewer', 'ФИО рецензента'],
  ['department_head', 'ФИО заведующего кафедрой'],
] as const;
const assignmentTexts = [
  ['construction', 'Конструктивные разработки'],
  ['safety_and_environment', 'БЖД и экология'],
  ['economic_justification', 'Технико-экономическое обоснование'],
  ['graphic_materials', 'Графический материал'],
] as const;
const assignmentDates = [
  ['approved_on', 'Дата утверждения задания'],
  ['order_date', 'Дата приказа'],
  ['issued_on', 'Дата выдачи задания'],
  ['due_on', 'Срок сдачи'],
] as const;

const control =
  'w-full min-w-0 rounded-xl border bg-secondary p-3 outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60';

export function VkrTitleFields({
  value = {},
  change,
}: {
  value?: VkrTitle;
  change: (patch: VkrTitle) => void;
}) {
  const consultants = value.consultants ?? [];
  return (
    <div className="space-y-4">
      <FormField
        label="Тема ВКР"
        maxLength={2000}
        value={value.topic ?? ''}
        onChange={(event) => change({ topic: event.currentTarget.value || null })}
      />
      <div className="grid gap-3 sm:grid-cols-2">
        {titleFields.map(([key, label]) => (
          <FormField
            key={key}
            label={label}
            maxLength={200}
            value={value[key] ?? ''}
            onChange={(event) => change({ [key]: event.currentTarget.value || null })}
          />
        ))}
      </div>
      <details className="space-y-3 rounded-xl border p-3">
        <summary className="cursor-pointer font-medium">Дополнительные данные титула</summary>
        <div className="grid gap-3 sm:grid-cols-2">
          {otherTitleFields.map(([key, label]) => (
            <FormField
              key={key}
              label={label}
              maxLength={200}
              value={value[key] ?? ''}
              onChange={(event) => change({ [key]: event.currentTarget.value || null })}
            />
          ))}
          <FormField
            label="Дата допуска"
            type="date"
            value={value.admitted_on ?? ''}
            onChange={(event) => change({ admitted_on: event.currentTarget.value || null })}
          />
        </div>
        <fieldset className="space-y-2 rounded-xl border p-3">
          <legend className="px-1 font-medium">Консультанты</legend>
          {consultants.map((consultant, index) => (
            <div className="grid gap-2 sm:grid-cols-2" key={index}>
              <FormField
                label={`ФИО консультанта ${index + 1}`}
                maxLength={200}
                value={consultant.full_name ?? ''}
                onChange={(event) => {
                  const full_name = event.currentTarget.value || null;
                  change({
                    consultants: consultants.map((item, i) =>
                      i === index ? { ...item, full_name } : item,
                    ),
                  });
                }}
              />
              <FormField
                label={`Раздел консультанта ${index + 1}`}
                maxLength={200}
                value={consultant.section ?? ''}
                onChange={(event) => {
                  const section = event.currentTarget.value || null;
                  change({
                    consultants: consultants.map((item, i) =>
                      i === index ? { ...item, section } : item,
                    ),
                  });
                }}
              />
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="justify-self-start"
                onClick={() => change({ consultants: consultants.filter((_, i) => i !== index) })}
              >
                Удалить консультанта {index + 1}
              </Button>
            </div>
          ))}
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={consultants.length >= 20}
            onClick={() => change({ consultants: [...consultants, {}] })}
          >
            Добавить консультанта
          </Button>
        </fieldset>
      </details>
    </div>
  );
}

export function VkrAssignmentFields({
  value = {},
  change,
}: {
  value?: VkrAssignment;
  change: (patch: VkrAssignment) => void;
}) {
  const prefix = useId();
  const rows = value.rows ?? [];
  return (
    <div className="space-y-4">
      <div className="space-y-2">
        <label htmlFor={`${prefix}-initial-data`} className="block font-medium">
          Исходные данные
        </label>
        <textarea
          id={`${prefix}-initial-data`}
          className={control}
          rows={3}
          maxLength={10000}
          value={value.initial_data ?? ''}
          onChange={(event) => change({ initial_data: event.currentTarget.value || null })}
        />
      </div>
      <details className="space-y-3 rounded-xl border p-3">
        <summary className="cursor-pointer font-medium">Дополнительные поля задания</summary>
        <div className="grid gap-3 sm:grid-cols-2">
          <FormField
            label="Номер приказа"
            maxLength={200}
            value={value.order_number ?? ''}
            onChange={(event) => change({ order_number: event.currentTarget.value || null })}
          />
          {assignmentDates.map(([key, label]) => (
            <FormField
              key={key}
              type="date"
              label={label}
              value={value[key] ?? ''}
              onChange={(event) => change({ [key]: event.currentTarget.value || null })}
            />
          ))}
          <label className="block space-y-2 font-medium">
            <span>Нагрузка руководителя</span>
            <select
              className={control}
              value={value.supervisor_workload ?? ''}
              onChange={(event) => {
                const workload = event.currentTarget.value;
                change({
                  supervisor_workload:
                    workload === 'staff' || workload === 'hourly' ? workload : null,
                });
              }}
            >
              <option value="">Не указана</option>
              <option value="staff">Штатная</option>
              <option value="hourly">Почасовая</option>
            </select>
          </label>
        </div>
        {assignmentTexts.map(([key, label]) => (
          <div key={key} className="space-y-2">
            <label htmlFor={`${prefix}-${key}`} className="block font-medium">
              {label}
            </label>
            <textarea
              id={`${prefix}-${key}`}
              className={control}
              rows={3}
              maxLength={10000}
              value={value[key] ?? ''}
              onChange={(event) => change({ [key]: event.currentTarget.value || null })}
            />
          </div>
        ))}
      </details>
      <fieldset className="space-y-3 rounded-xl border p-3">
        <legend className="px-1 font-medium">Разделы задания</legend>
        {rows.map((row, index) => {
          const number = index + 1;
          function update(patch: typeof row) {
            change({ rows: rows.map((item, i) => (i === index ? { ...item, ...patch } : item)) });
          }
          return (
            <div key={index} className="space-y-2 border-b pb-3">
              <FormField
                label={`Вопрос ${number}`}
                maxLength={500}
                value={row.question ?? ''}
                onChange={(event) => update({ question: event.currentTarget.value || null })}
              />
              <div className="grid gap-2 sm:grid-cols-2">
                <FormField
                  label={`Объём раздела ${number}, %`}
                  type="number"
                  min={0}
                  max={100}
                  step="any"
                  value={row.volume_percent ?? ''}
                  onChange={(event) =>
                    update({
                      volume_percent: Number.isFinite(event.currentTarget.valueAsNumber)
                        ? event.currentTarget.valueAsNumber
                        : null,
                    })
                  }
                />
                <FormField
                  label={`Срок раздела ${number}`}
                  type="date"
                  value={row.due_date ?? ''}
                  onChange={(event) => update({ due_date: event.currentTarget.value || null })}
                />
              </div>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                onClick={() => change({ rows: rows.filter((_, i) => i !== index) })}
              >
                Удалить строку {number}
              </Button>
            </div>
          );
        })}
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={rows.length >= 50}
          onClick={() => change({ rows: [...rows, {}] })}
        >
          Добавить строку задания
        </Button>
      </fieldset>
    </div>
  );
}
