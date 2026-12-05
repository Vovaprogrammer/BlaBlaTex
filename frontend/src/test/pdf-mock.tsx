import { useEffect, type ReactNode } from 'react';

// В jsdom нет canvas/Worker. Настоящий PDF.js проверяется отдельно в Chrome.
export function Document({
  file,
  children,
  onLoadSuccess,
}: {
  file: Blob;
  children: ReactNode;
  onLoadSuccess: (data: {
    numPages: number;
    getPage: () => Promise<{ getViewport: () => { width: number } }>;
  }) => void;
}) {
  useEffect(() => {
    onLoadSuccess({ numPages: 3, getPage: async () => ({ getViewport: () => ({ width: 600 }) }) });
    // Модель сообщает о загрузке один раз для каждого файла.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [file]);
  return <div>{children}</div>;
}
export function Page({
  pageNumber,
  onLoadSuccess,
}: {
  pageNumber: number;
  onLoadSuccess: (page: { originalWidth: number; originalHeight: number }) => void;
}) {
  useEffect(() => {
    onLoadSuccess({ originalWidth: 600, originalHeight: 800 });
    // Как в PDF.js, размеры доступны после загрузки страницы.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pageNumber]);
  return <p>Содержимое PDF: страница {pageNumber}</p>;
}
