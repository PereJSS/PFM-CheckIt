// Zona que se desplaza en horizontal (tablas y código en pantallas estrechas). Con foco y
// nombre: si no, quien usa el teclado no llega a lo que queda fuera
export default function ScrollArea({ as: Tag = "div", label, className = "", children }) {
  return (
    <Tag
      role="region"
      aria-label={label}
      tabIndex={0}
      className={`overflow-x-auto focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand-600 ${className}`}
    >
      {children}
    </Tag>
  );
}
