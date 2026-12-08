'use client';

import { LoaderCircle } from 'lucide-react';
import { forwardRef, type ButtonHTMLAttributes, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes, type TextareaHTMLAttributes } from 'react';
import { cn } from './lib';

// shadcn-style primitives, sized for a dense desktop shell.

type Variant = 'primary' | 'secondary' | 'ghost' | 'danger';

const variants: Record<Variant, string> = {
  primary: 'bg-accent text-[#0b1020] hover:bg-accent-strong font-medium',
  secondary: 'bg-panel-3 text-text hover:bg-border-strong border border-border',
  ghost: 'text-muted hover:text-text hover:bg-panel-3',
  danger: 'bg-danger/15 text-danger hover:bg-danger/25 border border-danger/30',
};

export const Button = forwardRef<HTMLButtonElement, ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: 'sm' | 'md' }>(
  function Button({ className, variant = 'secondary', size = 'md', type = 'button', ...props }, ref) {
    return (
      <button
        ref={ref}
        type={type}
        className={cn(
          'inline-flex items-center justify-center gap-1.5 rounded-md transition-colors disabled:pointer-events-none disabled:opacity-40',
          size === 'sm' ? 'h-7 px-2 text-xs' : 'h-8 px-3',
          variants[variant],
          className,
        )}
        {...props}
      />
    );
  },
);

export const IconButton = forwardRef<HTMLButtonElement, ButtonHTMLAttributes<HTMLButtonElement> & { label: string; active?: boolean }>(
  function IconButton({ className, label, active, type = 'button', ...props }, ref) {
    return (
      <button
        ref={ref}
        type={type}
        aria-label={label}
        title={label}
        aria-pressed={active}
        className={cn(
          'inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-muted transition-colors hover:bg-panel-3 hover:text-text disabled:pointer-events-none disabled:opacity-30',
          active && 'bg-panel-3 text-text',
          className,
        )}
        {...props}
      />
    );
  },
);

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(function Input({ className, ...props }, ref) {
  return (
    <input
      ref={ref}
      className={cn(
        'h-8 w-full rounded-md border border-border bg-panel-2 px-2.5 text-text placeholder:text-faint focus:border-accent focus:outline-none',
        className,
      )}
      {...props}
    />
  );
});

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement>>(function Textarea({ className, ...props }, ref) {
  return (
    <textarea
      ref={ref}
      className={cn(
        'w-full resize-none rounded-md border border-border bg-panel-2 px-2.5 py-2 leading-relaxed text-text placeholder:text-faint focus:border-accent focus:outline-none',
        className,
      )}
      {...props}
    />
  );
});

export function Select({ className, ...props }: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <select
      className={cn('h-8 rounded-md border border-border bg-panel-2 px-2 text-text focus:border-accent focus:outline-none', className)}
      {...props}
    />
  );
}

export function Kbd({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <kbd className={cn('rounded border border-border bg-panel-2 px-1.5 py-px font-mono text-[10px] text-muted', className)}>{children}</kbd>
  );
}

export function Spinner({ className }: { className?: string }) {
  return <LoaderCircle className={cn('h-3.5 w-3.5 animate-spin text-muted', className)} />;
}

export function SectionLabel({ children, action }: { children: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex h-7 items-center justify-between px-3 text-[11px] font-semibold uppercase tracking-wide text-faint">
      <span>{children}</span>
      {action}
    </div>
  );
}
