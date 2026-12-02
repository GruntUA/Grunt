/** Users and the colleague directory. */

export interface UserPublic {
  id: string
  email: string
  full_name: string
  roles: string[]
  created_at?: string | null
}

/** A person in the directory any signed-in user may pick from (share, assign, @mention). */
/** How one user reference (``owner``, Link->User...) is shown (#357). */
export interface UserDisplay {
  id: string
  name: string
  email?: string | null
  avatar?: string | null
}

export interface Colleague {
  id: string
  email: string
  full_name: string
  avatar?: string | null
}
