import { useNavigate } from 'react-router-dom'
import { ArrowLeft, Compass } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { Card } from '@/components/ui/Card'
import { EmptyState } from '@/components/ui/Misc'

export function NotFoundPage() {
  const navigate = useNavigate()
  return (
    <Card className="mx-auto max-w-lg">
      <EmptyState
        icon={<Compass />}
        title="Страница не найдена"
        description="Похоже, ссылка устарела или в адресе опечатка."
        action={
          <Button variant="primary" icon={<ArrowLeft className="size-4" />} onClick={() => navigate('/dashboard')}>
            На дашборд
          </Button>
        }
      />
    </Card>
  )
}
